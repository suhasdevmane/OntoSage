"""
Analytics Agent - Complex data analysis with code generation
"""

import sys

sys.path.append("/app")

from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple
from uuid import uuid4
from zoneinfo import ZoneInfo

import httpx

from orchestrator.llm_manager import TaskType, llm_manager
from shared.config import settings
from shared.models import ConversationState
from shared.utils import extract_code_from_llm_response, get_logger

logger = get_logger(__name__)

import re as _re_future  # noqa: E402 - kept beside the one pattern that uses it

#: A question about a FUTURE time ("tomorrow", "next week", "will ... be") -- BUG-1545.
_FUTURE_ASK_RE = _re_future.compile(
    r"\b(?:tomorrow|next\s+(?:hour|day|week|month|year|monday|tuesday|wednesday|thursday|friday|"
    r"saturday|sunday)|later\s+today|tonight|this\s+evening|in\s+\d+\s+(?:hours?|days?))\b"
    r"|\bwill\b[^?.!]{0,40}\bbe\b",
    _re_future.IGNORECASE,
)

#: The name every caller that names no file used to share. A turn that reads it reads whatever
#: the last writer left, which on the planner path was a file nine months old (BUG-898). Kept as
#: the parameter default so no caller's signature changes; `analyze` replaces it per call.
_DEFAULT_DATA_FILE = "current_data.json"

CODE_EXECUTOR_URL = f"http://{settings.CODE_EXECUTOR_HOST}:{settings.CODE_EXECUTOR_PORT}"


def _patch_plot_to_base64(code: str) -> str:
    """
    Patch LLM-generated code to output plots as base64 via stdout.

    Key problem solved: LLM often generates:
        plt.savefig('file.png')   # removed below
        plt.close()               # was NOT removed → figure closed before base64 capture
    Then the appended base64 block saved a blank/closed figure → blank white image.

    Fix: remove plt.close() / plt.show() so the figure stays open until the appended
    base64 block captures and closes it.
    """
    import re

    if "PLOT_BASE64" in code:
        return code  # Already uses base64 approach — includes its own plt.close()

    if "plt" not in code:
        return code  # No matplotlib usage

    # Remove file-based savefig calls (string literals and common variable names)
    code = re.sub(r"plt\.savefig\(['\"][^'\"]*['\"][^)]*\)\s*\n?", "", code)  # string arg
    code = re.sub(r"plt\.savefig\(filename[^)]*\)\s*\n?", "", code)
    code = re.sub(r"plt\.savefig\(output_path[^)]*\)\s*\n?", "", code)
    code = re.sub(r"plt\.savefig\(filepath[^)]*\)\s*\n?", "", code)
    code = re.sub(r"plt\.savefig\(path[^)]*\)\s*\n?", "", code)
    code = re.sub(r'print\s*\(\s*["\']PLOT_GENERATED:.*?\)\s*\n?', "", code)

    # Remove plt.close() and plt.show() — they close/discard the figure before the
    # base64 capture block below.  plt.close() will be called inside that block.
    code = re.sub(r"plt\.close\([^)]*\)\s*\n?", "", code)
    code = re.sub(r"plt\.show\([^)]*\)\s*\n?", "", code)

    # Append base64 output block (includes plt.close() at the right moment)
    code = code.rstrip() + (
        "\nimport base64 as _b64, io as _bio\n"
        "_buf = _bio.BytesIO()\n"
        "plt.savefig(_buf, format='png', bbox_inches='tight', dpi=100)\n"
        "plt.close()\n"
        "_buf.seek(0)\n"
        "print('PLOT_BASE64: ' + _b64.b64encode(_buf.read()).decode('utf-8'))\n"
    )
    return code


class AnalyticsAgent:
    """Generates and executes analytical Python code"""

    def __init__(self):
        self.max_retries = 3

    @staticmethod
    def _repair_budget_s() -> float:
        """How long this lane may spend repairing before it must let the turn finish.

        DERIVED from the workflow deadline, not a number of its own. The failure being
        prevented is the analytics lane consuming the entire request budget in retries and
        the turn dying with nothing to show — so the bound has to be expressed as a
        fraction of the same clock the turn is racing, or the two drift apart the moment
        either is tuned (the shape of BUG-473, where two deadlines in two files could not
        see each other).

        Half the workflow's time: enough for a repair or two on a local model, and it
        still leaves the fetch that already happened and the narration that has to follow.
        """
        try:
            total = float(getattr(settings, "WORKFLOW_TIMEOUT_S", 0) or 0)
        except (TypeError, ValueError):
            total = 0.0
        return (total * 0.5) if total > 0 else 120.0

    async def analyze(
        self,
        state: ConversationState,
        user_query: str,
        data: Optional[Dict[str, Any]] = None,
        sensor_metadata: Optional[Dict[str, Dict[str, str]]] = None,
        data_filename: str = _DEFAULT_DATA_FILE,
    ) -> Dict[str, Any]:
        """
        Generate and execute analytics code

        Args:
            state: Conversation state
            user_query: User's analysis request
            data: Optional data from previous SQL/SPARQL queries
            sensor_metadata: Mapping of UUIDs to human-readable labels
            data_filename: Name of the file where data is saved (for isolation)

        Returns:
            Dict with 'code', 'output', 'error', 'visualizations'
        """
        try:
            logger.info("=" * 80)
            logger.info("🔬 ANALYTICS AGENT: Starting Analysis")
            logger.info("=" * 80)
            logger.info(f"📥 User Query: {user_query}")

            # Validate and normalize data structure
            if not data or not isinstance(data, dict):
                data = {"data": []}
            if "data" not in data:
                data = {"data": []}

            # The named calendar day, if any, bounds the rows this analysis may read (BUG-1437).
            # Idempotent with the node's own narrowing; kept here so this method is correct when
            # called directly (the planner does). The window is kept for the no-data message.
            _named_window = None
            _named_label = ""
            _tz = None
            try:
                from orchestrator.services.requested_interval import (
                    STAMP,
                    building_tz,
                    restrict_to_named_day,
                    to_local,
                )

                _tz = building_tz(getattr(state, "building_id", None))
                data, _named_window, _ = restrict_to_named_day(data, user_query, _tz)
                if _named_window is not None:
                    _local_day = to_local(datetime.strptime(_named_window[0], STAMP), _tz)
                    _named_label = _local_day.strftime("%d %b %Y")
            except Exception as _nd_err:  # never let a window check cost the answer
                logger.debug(f"[analytics] named-day narrowing skipped: {_nd_err}")

            # BUG-1451: the window actually resolved for THIS fetch, so an energy total's
            # coverage can be checked against it in `_format_analysis` -- no new query. Prefer
            # the named-day bounds above (BUG-1437, relative words only); fall back to whatever
            # the sql node resolved and left on the bus, which also covers an explicit calendar
            # date ("6 October") that the named-day resolver does not match.
            _energy_window = _named_window
            if _energy_window is None:
                try:
                    _bus_start = state.intermediate_results.get("start_date")
                    _bus_end = state.intermediate_results.get("end_date")
                    if _bus_start and _bus_end:
                        _energy_window = (str(_bus_start), str(_bus_end))
                except Exception:  # never let a window check cost the answer
                    pass

            data_count = len(data.get("data", []))
            logger.info(f"📊 Data Records: {data_count}")

            # THE FILE THE GENERATED CODE READS IS THIS TURN'S, OR IT IS NOT READ (BUG-898).
            #
            # `data_filename` defaults to one shared name, and the generated code is told to
            # read `/app/outputs/data/<data_filename>`. Only the main workflow ever WROTE a
            # file, and it writes a per-conversation one; the planner calls this method with
            # no filename at all. So a planner turn read the default name — a file last
            # written on 2025-12-17 — and computed over 119 rows of a sensor nobody asked
            # for. Measured live 2026-09-30: "how does observed occupancy compare with the
            # design occupancy of room 1.25?" reported a mean of 5,178.52 "persons" for a
            # seminar room declared at 20, with the SAME figures to two decimal places on two
            # runs a day apart, because a static file cannot vary.
            #
            # Two changes, and each one alone would have prevented it: the shared name is
            # replaced by a name unique to this call, and this call writes its own data there.
            if data_filename == _DEFAULT_DATA_FILE:
                data_filename = f"turn_{uuid4().hex}_data.json"
            self._write_turn_data(data, sensor_metadata, data_filename)

            # Check if we have any data
            if data_count == 0:
                logger.warning("⚠️  No data available for analysis")
                # Build a context-aware, user-friendly message
                sql_result = state.intermediate_results.get("sql_result", {})

                # A DELIBERATE decline is not an absence of data, and must not be
                # re-explained as one (V7-T24). When the SQL lane refused a question as too
                # broad it returns no rows, and the message below then told the user their
                # "sensor might not be actively transmitting" — blaming the building for a
                # choice the system made, and sending them to fix the wrong thing. Measured:
                # a 288-sensor question declined correctly, and the user saw
                # "No readings were found for Floor_5".
                if sql_result.get("too_broad"):
                    return {
                        "success": False,
                        "code": None,
                        "output": None,
                        "error": "question_too_broad",
                        "formatted_response": sql_result.get("formatted_response", ""),
                    }
                entities = state.intermediate_results.get("entities", [])
                time_range = state.intermediate_results.get("time_range", {})
                entity_hint = (
                    f" for **{entities[0]}**" if entities else " for the requested sensor(s)"
                )
                time_hint = ""
                if _named_window is not None:
                    # The named day is what was asked about, not the fetch's wider window.
                    time_hint = f" on {_named_label}"
                elif time_range:
                    start = time_range.get("start_time", "")
                    end = time_range.get("end_time", "")
                    if start or end:
                        time_hint = f" in the period {start[:10] if start else ''}–{end[:10] if end else 'now'}"

                if not sql_result.get("success"):
                    # The SQL query itself failed (connection error, schema mismatch, etc.)
                    # Prefer the pre-built message from the SQL agent (it has building-specific
                    # context about which sensor types are available). Fall back to generic.
                    sql_msg = sql_result.get("formatted_response")
                    user_msg = sql_msg or (
                        f"I wasn't able to retrieve sensor readings{entity_hint}{time_hint}. "
                        "This may be because the sensor type isn't monitored in this building, "
                        "or the data isn't available for the requested time window. "
                        "Try asking about temperature, CO₂, humidity, or air quality — "
                        "these are the sensor types actively monitored here."
                    )
                    return {
                        "success": False,
                        "code": None,
                        "output": None,
                        "error": "sql_query_failed",
                        "formatted_response": user_msg,
                    }
                else:
                    # SQL succeeded but returned no rows (no data for that period)
                    return {
                        "success": False,
                        "code": None,
                        "output": None,
                        "error": "no_data_available",
                        "formatted_response": (
                            f"No readings were found{entity_hint}{time_hint}. "
                            "The sensor may not have recorded any data in that period, "
                            "or the sensor might not be actively transmitting. "
                            "Try a more recent time window, or check another sensor zone."
                        ),
                    }

            if sensor_metadata:
                logger.info(f"🏷️  Sensor Metadata: {len(sensor_metadata)} sensors")
                for uuid, meta in sensor_metadata.items():
                    logger.info(f"   - {uuid[:20]}... → {meta.get('label', 'N/A')}")

            # WB-14: a PER-FLOOR comparison is already computed deterministically from the rows
            # (series_summary.summarise_groups). Generating and sandbox-running Python over
            # 17,160 rows to recompute it took ~95 s and pushed "Which floor is the warmest
            # right now?" past the 150 s pipeline timeout. When the rows span floors and
            # aggregate cleanly, narrate from those figures and skip code generation.
            # A QUESTION ABOUT TIME NEEDS A SHAPE OVER TIME (BUG-626). The per-floor summary
            # above is a mean per floor across the WHOLE window, and "how has the temperature
            # on floor 3 changed over the last week?" was answered "No change data available"
            # from a week of readings that had been fetched and handed over — because a mean
            # over a week cannot show a change within it. Same rows, bucketed by period.
            _period_summary = None
            try:
                from orchestrator.services.series_summary import (
                    asks_how_it_changed,
                    summarise_groups,
                    summarise_periods,
                )

                _floor_summary = summarise_groups(
                    data.get("data", []), sensor_metadata or {}, key="floor"
                )
                if asks_how_it_changed(user_query):
                    _period_summary = summarise_periods(
                        data.get("data", []), sensor_metadata or {}, user_query
                    )
                    if _period_summary:
                        logger.info("[analytics] per-period figures computed in code")
            except Exception as _fs_err:  # never cost the answer
                logger.debug(f"[analytics] deterministic summary skipped: {_fs_err}")
                _floor_summary = None
            # Both, when the question spans floors AND asks how they changed: "which floor
            # rose most this week" needs the per-floor split and the per-period shape, and
            # dropping either answers half the question.
            if _period_summary and not _period_summary.startswith("Per-period aggregates were NOT"):
                _floor_summary = (
                    f"{_floor_summary}\n\n{_period_summary}"
                    if _floor_summary
                    and not _floor_summary.startswith("Per-floor aggregates were NOT")
                    else _period_summary
                )
            if _floor_summary and not _floor_summary.startswith("Per-floor aggregates were NOT"):
                logger.info("[analytics] per-floor figures computed in code — no code generation")
                result = {"success": True, "code": None, "output": _floor_summary, "error": None}
                formatted, media = await self._format_analysis(
                    result,
                    user_query,
                    sensor_metadata,
                    rows=data.get("data", []),
                    declared=self._declared_figures_note(state),
                    window=_energy_window,
                    tz_name=_tz,
                )
                return {
                    "success": True,
                    "code": None,
                    "output": _floor_summary,
                    "error": None,
                    "formatted_response": formatted,
                    "media": media,
                    "method": "per_floor_summary",
                }

            # Step 1: Generate Python code
            logger.info("\n🤖 Step 1: Generating Python analytics code...")
            code = await self._generate_code(
                user_query,
                data,
                sensor_metadata,
                data_filename,
                user_id=state.user_id,
                recipe_hints=state.intermediate_results.get("recipe_hints"),
            )
            logger.info(f"✅ Code generated ({len(code)} chars)")

            # Step 2: Execute code with retries
            logger.info("\n⚙️  Step 2: Executing code...")
            # Provide data context so fallback code can still access raw_data_json if needed
            result = await self._execute_with_retries(
                code, user_query, data, sensor_metadata, data_filename
            )

            if result.get("success"):
                logger.info(f"✅ Execution successful")
                logger.info(f"📤 Output: {result.get('output', 'None')[:200]}...")
            else:
                logger.error(f"❌ Execution failed: {result.get('error')}")

            # Step 3: Format results
            logger.info("\n📝 Step 3: Formatting results...")
            formatted, media = await self._format_analysis(
                result,
                user_query,
                sensor_metadata,
                rows=data.get("data", []),
                declared=self._declared_figures_note(state),
                window=_energy_window,
                tz_name=_tz,
            )
            logger.info(f"✅ Formatted response generated")
            logger.info("=" * 80)

            return {
                "success": True,
                "code": result.get("code"),
                "output": result.get("output"),
                "error": result.get("error"),
                "formatted_response": formatted,
                "media": media,
            }

        except Exception as e:
            logger.error(f"Analytics error: {e}", exc_info=True)
            return {
                "success": False,
                "error": str(e),
                "code": None,
                "output": None,
                "formatted_response": (
                    "I encountered an issue processing your request. "
                    "Please try rephrasing your question, or ask about a specific "
                    "zone or sensor (e.g. 'temperature in Zone 5.28', 'CO₂ in Zone 5.08')."
                ),
            }

    @staticmethod
    def _query_wants_chart(user_query: str, query_lower: str) -> bool:
        """True when the user is asking for a chart/plot/graph (negation-aware).

        Mirrors ``WorkflowOrchestrator._user_wants_visualization`` so that template
        selection here and pipeline routing in the workflow agree on what counts
        as a visualization request.
        """
        try:
            from orchestrator.workflow import WorkflowOrchestrator as _WO

            return _WO._user_wants_visualization(user_query)
        except Exception:
            _viz_pos = frozenset(
                [
                    "plot",
                    "chart",
                    "graph",
                    "visualize",
                    "visualise",
                    "show trend",
                    "show graph",
                    "show chart",
                    "show plot",
                    "line chart",
                    "bar chart",
                    "time series",
                    "histogram",
                    "scatter plot",
                    "heatmap",
                    "generate chart",
                    "draw chart",
                ]
            )
            _viz_neg = (
                "do not",
                "don't",
                "dont",
                "no chart",
                "no graph",
                "no plot",
                "no visual",
                "without chart",
                "without graph",
                "without plot",
                "skip chart",
                "skip graph",
                "just text",
                "text only",
                "numbers only",
                "stats only",
                "data only",
                "no viz",
            )
            return any(w in query_lower for w in _viz_pos) and not any(
                n in query_lower for n in _viz_neg
            )

    @staticmethod
    def _write_turn_data(
        data: Dict[str, Any],
        sensor_metadata: Optional[Dict[str, Dict[str, str]]],
        data_filename: str,
    ) -> bool:
        """Write THIS turn's rows to the file the generated code will be told to read.

        Returns whether it was written. A failure is logged and nothing else: the templates
        read the rows handed to them in-process first, so a turn whose file cannot be written
        still computes over its own data rather than over someone else's.
        """
        import json
        import os

        try:
            os.makedirs(settings.OUTPUT_DATA_DIR, exist_ok=True)
            path = os.path.join(settings.OUTPUT_DATA_DIR, data_filename)
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(
                    {"data": data.get("data", []), "metadata": sensor_metadata or {}},
                    fh,
                    default=str,
                )
            return True
        except Exception as exc:  # writing a scratch file must never cost the turn
            logger.warning(f"[analytics] turn data not written to {data_filename}: {exc}")
            return False

    def _get_template_code(
        self,
        user_query: str,
        sensor_metadata: Optional[Dict[str, Dict[str, str]]] = None,
        data_filename: str = _DEFAULT_DATA_FILE,
    ) -> Optional[str]:
        """
        Try to match user query to a pre-defined analytics template.
        Returns Python code if matched, None otherwise.
        """
        import json

        query_lower = user_query.lower()

        # Compute the chart intent ONCE, up front.  A visualization request must
        # take priority over the stats-only templates (1-6) below — otherwise a
        # query like "plot the AVERAGE temperature" is intercepted by the
        # average template and returns text with no chart.  Templates 1-6 are
        # therefore guarded with `not _wants_viz`, and the chart template (7a)
        # fires whenever a chart is requested.
        _wants_viz = self._query_wants_chart(user_query, query_lower)

        # Build sensor map for the code
        sensor_map_str = "{}"
        sensor_unit_map_str = "{}"
        if sensor_metadata:
            # Create a simple dict string: {'uuid': 'label', ...}
            simple_map = {k: v.get("label", k) for k, v in sensor_metadata.items()}
            sensor_map_str = json.dumps(simple_map)
            simple_units = {k: v.get("unit", "") for k, v in sensor_metadata.items()}
            sensor_unit_map_str = json.dumps(simple_units)
        from orchestrator.services.chart_words import title_and_axis

        chart_words_str = json.dumps(list(title_and_axis(sensor_metadata)))

        # Common setup code for all templates
        try:
            setup_code = f"""
import pandas as pd
import json

# Sensor Metadata
sensor_map = {sensor_map_str}
sensor_unit_map = {sensor_unit_map_str}
chart_title, chart_axis = {chart_words_str}

def get_label(uuid):
    return sensor_map.get(uuid, uuid)

def get_unit(uuid):
    return sensor_unit_map.get(uuid, "")

# Initialize empty DataFrame
df = pd.DataFrame(columns=['uuid', 'value', 'timestamp'])

# Load data
#
# THIS TURN'S OWN ROWS COME FIRST (BUG-898). `raw_data_json` is prepended to this code by
# the caller and holds exactly the rows this question fetched. The file underneath it is a
# shared path: nothing on the planner path wrote it, so this template read a file last
# written on 2025-12-17 and reported a seminar room's occupancy as 4,401.86 persons. The
# file is kept only for a caller that writes one and passes no rows.
try:
    full_data = raw_data_json
except NameError:
    full_data = None
try:
    if full_data is None:
        # Using pandas to read JSON to bypass potential sandbox restrictions
        full_data = pd.read_json('/app/outputs/data/{data_filename}', typ='series')

    if 'data' in full_data:
        temp_df = pd.DataFrame(full_data['data'])
        if not temp_df.empty:
            df = temp_df

    if not df.empty:
        # Normalize column names — SQL agent sometimes returns 'sensor_uuid' instead of 'uuid'
        if 'sensor_uuid' in df.columns and 'uuid' not in df.columns:
            df = df.rename(columns={{'sensor_uuid': 'uuid'}})
        # Data preparation
        df['value'] = pd.to_numeric(df['value'], errors='coerce')
        df['timestamp'] = pd.to_datetime(df['timestamp'], errors='coerce')
        df = df.dropna(subset=['value', 'timestamp'])

except Exception as e:
    print(f"Error processing data: {{e}}")

if df.empty:
    print("No valid data available for analysis.")
    # Ensure columns exist to prevent KeyError in subsequent steps
    df = pd.DataFrame(columns=['uuid', 'value', 'timestamp'])
"""
        except Exception as e:
            logger.error(f"Error constructing setup_code: {e}")
            return None

        # Template 1: Latest + Average (combined)
        if (
            not _wants_viz
            and any(w in query_lower for w in ["average", "mean", "avg"])
            and any(w in query_lower for w in ["current", "latest", "now", "recent"])
        ):
            return (
                setup_code
                + """
# Calculate Average and Latest
avg_results = df.groupby('uuid')['value'].mean()
latest_indices = df.groupby('uuid')['timestamp'].idxmax()
latest_df = df.loc[latest_indices].set_index('uuid')

print("Latest and Average Values:")
for uuid, avg_val in avg_results.items():
    unit = get_unit(uuid)
    unit_str = f" {unit}" if unit else ""
    if uuid in latest_df.index:
        latest_row = latest_df.loc[uuid]
        print(f"Sensor: {get_label(uuid)}")
        print(f"Latest: {latest_row['value']:.2f}{unit_str} at {latest_row['timestamp']}")
        print(f"Average: {avg_val:.2f}{unit_str}")
        print("-" * 20)
"""
            )

        # Template 2: Average/Mean
        if not _wants_viz and any(w in query_lower for w in ["average", "mean", "avg"]):
            return (
                setup_code
                + """
# Calculate Average
results = df.groupby('uuid')['value'].mean()

print("Average Values:")
for uuid, val in results.items():
    unit = get_unit(uuid)
    unit_str = f" {unit}" if unit else ""
    print(f"Sensor: {get_label(uuid)}")
    print(f"Average: {val:.2f}{unit_str}")
    print("-" * 20)
"""
            )

        # Template 3: Maximum/Peak
        if not _wants_viz and any(w in query_lower for w in ["maximum", "max", "peak", "highest"]):
            return (
                setup_code
                + """
# Calculate Maximum
results = df.groupby('uuid')['value'].max()

print("Maximum Values:")
for uuid, val in results.items():
    unit = get_unit(uuid)
    unit_str = f" {unit}" if unit else ""
    print(f"Sensor: {get_label(uuid)}")
    print(f"Max: {val:.2f}{unit_str}")
    print("-" * 20)
"""
            )

        # Template 4: Minimum/Lowest
        if not _wants_viz and any(w in query_lower for w in ["minimum", "min", "lowest"]):
            return (
                setup_code
                + """
# Calculate Minimum
results = df.groupby('uuid')['value'].min()

print("Minimum Values:")
for uuid, val in results.items():
    unit = get_unit(uuid)
    unit_str = f" {unit}" if unit else ""
    print(f"Sensor: {get_label(uuid)}")
    print(f"Min: {val:.2f}{unit_str}")
    print("-" * 20)
"""
            )

        # Template 5: Latest/Current
        if not _wants_viz and any(w in query_lower for w in ["current", "latest", "now", "recent"]):
            return (
                setup_code
                + """
# Get Latest Values
latest_indices = df.groupby('uuid')['timestamp'].idxmax()
latest_df = df.loc[latest_indices]

print("Latest Readings:")
for _, row in latest_df.iterrows():
    uuid = row['uuid']
    unit = get_unit(uuid)
    unit_str = f" {unit}" if unit else ""
    print(f"Sensor: {get_label(uuid)}")
    print(f"Value: {row['value']:.2f}{unit_str}")
    print(f"Time: {row['timestamp']}")
    print("-" * 20)
"""
            )

        # Template 6: Count
        if not _wants_viz and any(
            w in query_lower for w in ["count", "how many readings", "number of readings"]
        ):
            return (
                setup_code
                + """
# Count Readings
results = df.groupby('uuid').size()

print("Data Point Counts:")
for uuid, count in results.items():
    print(f"Sensor: {get_label(uuid)}")
    print(f"Count: {count}")
    print("-" * 20)
"""
            )

        # Template 7a: chart + stats.  `_wants_viz` was computed once at the top
        # of this method and the stats-only templates above are guarded by it,
        # so a visualization request always reaches this branch.
        if _wants_viz:
            return (
                setup_code
                + """
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import matplotlib.dates as mdates
import base64, io as _bio

if df.empty:
    print("No sensor data found.")
else:
    latest_idx = df.groupby('uuid')['timestamp'].idxmax()
    latest_df  = df.loc[latest_idx]
    print(f"Sensor readings ({len(df)} data points):")
    for _, row in latest_df.iterrows():
        u = row['uuid']
        unit = get_unit(u); unit_str = f" {unit}" if unit else ""
        s = df[df['uuid'] == u]['value']
        print(f"Sensor : {get_label(u)}")
        print(f"Latest : {row['value']:.2f}{unit_str}  at  {row['timestamp']}")
        print(f"Mean   : {s.mean():.2f}{unit_str}  |  Median: {s.median():.2f}{unit_str}")
        print(f"Min    : {s.min():.2f}{unit_str}  |  Max   : {s.max():.2f}{unit_str}")
        print("-" * 40)

    try:
        plt.style.use('seaborn-v0_8-darkgrid')
    except Exception:
        pass
    fig, ax = plt.subplots(figsize=(12, 5))
    uuids  = df['uuid'].unique()
    colors = plt.cm.tab10.colors
    for i, u in enumerate(uuids[:8]):
        sub = df[df['uuid'] == u].sort_values('timestamp')
        if sub.empty:
            continue
        lbl  = get_label(u)
        unit = get_unit(u); unit_str = f" ({unit})" if unit else ""
        ax.plot(sub['timestamp'], sub['value'],
                label=f"{lbl}{unit_str}", color=colors[i % len(colors)],
                linewidth=1.5, alpha=0.85)
    ax.set_title(chart_title, fontsize=14, fontweight='bold', pad=12)
    ax.set_xlabel("Time", fontsize=11)
    ax.set_ylabel(chart_axis, fontsize=11)
    ax.xaxis.set_major_formatter(mdates.DateFormatter('%d %b %H:%M'))
    fig.autofmt_xdate(rotation=30)
    if len(uuids) > 1:
        ax.legend(loc='upper left', fontsize=9)
    plt.tight_layout()
    _buf = _bio.BytesIO()
    plt.savefig(_buf, format='png', bbox_inches='tight', dpi=120)
    plt.close(fig)
    _buf.seek(0)
    print("PLOT_BASE64: " + base64.b64encode(_buf.read()).decode('utf-8'))
"""
            )

        # Template 7b: Stats-only fallback (no chart) — default for all other queries
        return (
            setup_code
            + """
if df.empty:
    print("No sensor data found.")
else:
    latest_idx = df.groupby('uuid')['timestamp'].idxmax()
    latest_df  = df.loc[latest_idx]
    print(f"Sensor readings ({len(df)} data points):")
    for _, row in latest_df.iterrows():
        u = row['uuid']
        unit = get_unit(u); unit_str = f" {unit}" if unit else ""
        s = df[df['uuid'] == u]['value']
        print(f"Sensor : {get_label(u)}")
        print(f"Latest : {row['value']:.2f}{unit_str}  at  {row['timestamp']}")
        print(f"Mean   : {s.mean():.2f}{unit_str}  |  Median: {s.median():.2f}{unit_str}")
        print(f"Min    : {s.min():.2f}{unit_str}  |  Max   : {s.max():.2f}{unit_str}")
        print(f"Std Dev: {s.std():.2f}{unit_str}")
        print("-" * 40)
"""
        )

    async def _generate_code(
        self,
        user_query: str,
        data: Optional[Dict[str, Any]] = None,
        sensor_metadata: Optional[Dict[str, Dict[str, str]]] = None,
        data_filename: str = _DEFAULT_DATA_FILE,
        user_id: str = "default_user",
        recipe_hints: Optional[List[Dict[str, Any]]] = None,
    ) -> str:
        """Generate Python analytics code using LLM"""

        # Try to use a template first
        template_code = self._get_template_code(user_query, sensor_metadata, data_filename)
        if template_code:
            logger.info("✅ Using pre-defined analytics template")
            return template_code

        # We don't put the full data in the prompt to save tokens,
        # but we describe the structure.
        data_preview = str(data)[:500] + "..." if data else "No data provided"

        # Get current time in building's local timezone
        try:
            local_time = datetime.now(ZoneInfo(settings.BUILDING_TIMEZONE))
            current_time_str = local_time.strftime("%A, %B %d, %Y, %H:%M %Z")
            timestamp_str = local_time.strftime("%Y%m%d_%H%M%S")
        except Exception:
            local_time = datetime.now()
            current_time_str = local_time.strftime("%A, %B %d, %Y, %H:%M (UTC)")
            timestamp_str = local_time.strftime("%Y%m%d_%H%M%S")

        # Build sensor metadata context
        metadata_context = ""
        if sensor_metadata:
            metadata_context = "\n\nSensor Metadata (UUID to human-readable name mapping):\n"
            for uuid, meta in sensor_metadata.items():
                metadata_context += f"  - UUID: {uuid} → Label: {meta['label']}\n"
            metadata_context += "\nIMPORTANT: The 'uuid' column in the data contains these UUID values (e.g., '1e87a383-b1b9-41e2-8f8d-a4d295ebf26a'), NOT the human-readable labels. When filtering data, use the actual UUID values from the 'uuid' column, not the sensor names."

        # T05: inject HBCO recipe thresholds when present
        _recipe_hints = recipe_hints or []
        if _recipe_hints:
            metadata_context += "\n\nAnalytics Recipe Guidance (from HBCO):\n"
            for _rh in _recipe_hints:
                metadata_context += (
                    f"  - Concept: {_rh.get('concept_id')} | Recipe: {_rh.get('recipe_id')}\n"
                )
                metadata_context += f"    Description: {_rh.get('description')}\n"
                _params = _rh.get("params") or {}
                if _params:
                    metadata_context += f"    Thresholds: {_params}\n"
                _tmpl = _rh.get("answer_template", "")
                if _tmpl:
                    metadata_context += f"    Answer template: {_tmpl}\n"
            metadata_context += "  Apply these thresholds when evaluating sensor values.\n"

        plot_filename = f"plot_{user_id}_{timestamp_str}.png"

        code_prompt = f"""You are a Python data analytics expert. Generate code to analyze smart building data.
Current Date and Time: {current_time_str}

User Request: {user_query}

DATA CONTEXT:
- The data is saved locally in a standard JSON format at: `/app/outputs/data/{data_filename}`
- Structure: {{"data": [{{"timestamp": "...", "uuid": "...", "value": ...}}, ...], "metadata": {{...}}}}
- NOTE: The UUID column may be named 'uuid' OR 'sensor_uuid' — after reading, rename it: if 'sensor_uuid' in df.columns: df = df.rename(columns={{'sensor_uuid': 'uuid'}})
- You MUST read the data from this file using pandas.
{metadata_context}

Generate Python code that:
1. Starts with necessary import statements (pandas, json, matplotlib.pyplot, seaborn, etc.)
2. Reads the data from file: `df = pd.read_json('/app/outputs/data/{data_filename}', typ='series')`
   - Note: The file contains a "data" key with the list of records.
   - Recommended approach:
     ```python
     import pandas as pd
     # Read using pandas to bypass sandbox 'open' restriction
     full_data = pd.read_json('/app/outputs/data/{data_filename}', typ='series')
     df = pd.DataFrame(full_data['data'])
     ```

3. Ensures 'value' is numeric: `df['value'] = pd.to_numeric(df['value'], errors='coerce')`
4. Ensures 'timestamp' is datetime: `df['timestamp'] = pd.to_datetime(df['timestamp'], errors='coerce')`
5. Filter by the ACTUAL UUID value from the 'uuid' column (not by sensor label/name).
6. Performs the requested analysis (calculate stats, aggregations, etc.).
7. Prints results using human-readable sensor labels for clarity.
8. Handle empty data gracefully (check if filtered DataFrame is empty).

VISUALIZATION INSTRUCTIONS:
If the user asks for a graph, chart, or plot:
1. Use matplotlib or seaborn to create the plot.
2. Use a professional style (e.g., `plt.style.use('seaborn-v0_8')` or similar).
3. Add proper titles, labels, and legends.
4. Encode the plot as base64 and print it — do NOT use plt.savefig() to a file:
   ```python
   import base64, io as _io
   _buf = _io.BytesIO()
   plt.savefig(_buf, format='png', bbox_inches='tight', dpi=100)
   plt.close()
   _buf.seek(0)
   print("PLOT_BASE64: " + base64.b64encode(_buf.read()).decode('utf-8'))
   ```
5. Do NOT use plt.savefig('/app/outputs/...') or any file path — only use the base64 method above.

Available libraries: pandas, numpy, matplotlib, seaborn, plotly, datetime, json, math, statistics, time

Code Structure:
```python
import pandas as pd
import json
import matplotlib.pyplot as plt
import seaborn as sns

# Load data from file
full_data = pd.read_json('/app/outputs/data/{data_filename}', typ='series')
df = pd.DataFrame(full_data['data'])


# Data preparation
df['value'] = pd.to_numeric(df['value'], errors='coerce')
df['timestamp'] = pd.to_datetime(df['timestamp'], errors='coerce')

# Filter by actual UUID (e.g., 'aa1c2b1f-c59d-44bf-af24-08ced2ff7ffb')
sensor_uuid = 'actual_uuid_here'
filtered_df = df[df['uuid'] == sensor_uuid]

# Check if data exists
if filtered_df.empty:
    print("No data available for this sensor.")
else:
    # Analysis
    mean_val = filtered_df['value'].mean()
    print(f"Mean Value: {{mean_val}}")
    
    # Visualization (if requested)
    plt.figure(figsize=(10, 6))
    sns.lineplot(data=filtered_df, x='timestamp', y='value')
    plt.title('Temperature over Time')
    import base64, io as _io
    _buf = _io.BytesIO()
    plt.savefig(_buf, format='png', bbox_inches='tight', dpi=100)
    plt.close()
    _buf.seek(0)
    print("PLOT_BASE64: " + base64.b64encode(_buf.read()).decode('utf-8'))
```

Respond with ONLY the Python code, wrapped in ```python blocks."""

        # EVERY LLM CALL IN THIS LANE, TIMED AND SIZED.
        #
        # A comparison question was measured at 63s, 94s, 109s and once past a 420s
        # deadline (CAVEAT-467), and the six minutes before that timeout carried NO log
        # line at all — the lane could not be told apart from a hang. Each call here is on
        # a local model and each retry pays the full cost again, so the number of calls
        # matters as much as the size of any one of them.
        import time as _t

        _t0 = _t.time()
        logger.info("[analytics] code prompt %d chars — generating", len(code_prompt))
        response = await llm_manager.generate(code_prompt, task_type=TaskType.ANALYTICS)
        logger.info("[analytics] code generated in %.1fs", _t.time() - _t0)

        # Extract code from response
        code = extract_code_from_llm_response(response)

        # Patch any LLM-generated code that still uses the old file-save pattern
        code = _patch_plot_to_base64(code)

        logger.info(f"Generated analytics code:\n{code}")
        return code

    async def _execute_with_retries(
        self,
        code: str,
        user_query: str,
        data: Optional[Dict[str, Any]] = None,
        sensor_metadata: Optional[Dict[str, Dict[str, str]]] = None,
        data_filename: str = _DEFAULT_DATA_FILE,
    ) -> Dict[str, Any]:
        """Execute code with automatic error fixing, inside a time budget."""
        import time as _t

        started = _t.time()
        for attempt in range(self.max_retries):
            try:
                # Execute code via code executor service
                result = await self._execute_code(code, data)

                if result.get("success"):
                    logger.info(f"Code executed successfully on attempt {attempt + 1}")
                    # Map stdout to output for consistency
                    output = result.get("stdout") or result.get("output") or ""
                    return {"success": True, "code": code, "output": output, "error": None}
                else:
                    error = result.get("error", "Unknown error")
                    logger.warning(f"Execution failed (attempt {attempt + 1}): {error}")

                    # STOP REPAIRING WHILE THERE IS STILL TIME TO SPEAK.
                    #
                    # Each repair is a full LLM call on the local model, ~60s, and the
                    # loop had no idea what time it was. Measured on "Compare average CO2
                    # on floor 1 versus floor 3 over the last week" (CAVEAT-467): the
                    # workflow died at its 420s deadline mid-repair and the user got
                    # NOTHING — not the failure, not the rows that were fetched, not a
                    # word. The same question answered in 63s, 87s and 109s on other runs,
                    # so the variance is entirely in how many repairs it needed.
                    #
                    # Spending the last of the budget on another attempt trades a partial
                    # answer for a total loss. Returning here leaves the narration step
                    # its share, so the turn says what happened.
                    spent = _t.time() - started
                    if attempt < self.max_retries - 1 and spent > self._repair_budget_s():
                        logger.warning(
                            "[analytics] %.0fs spent over %d attempt(s), budget %.0fs — "
                            "stopping repairs so the turn can still answer",
                            spent,
                            attempt + 1,
                            self._repair_budget_s(),
                        )
                        return {
                            "success": False,
                            "code": code,
                            "output": None,
                            "error": error,
                            "gave_up_early": True,
                        }

                    if attempt < self.max_retries - 1:
                        # Try to fix the code
                        code = await self._fix_code(
                            code, error, user_query, sensor_metadata, data_filename
                        )
                    else:
                        return {"success": False, "code": code, "output": None, "error": error}

            except Exception as e:
                logger.error(f"Execution exception (attempt {attempt + 1}): {e}")
                if attempt == self.max_retries - 1:
                    return {"success": False, "code": code, "output": None, "error": str(e)}

        return {"success": False, "code": code, "output": None, "error": "Max retries exceeded"}

    async def _execute_code(
        self, code: str, data: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        """Execute code via code executor service"""

        # Prepend data if available — use json.loads() to prevent triple-quote injection
        if data:
            import base64
            import json

            data_b64 = base64.b64encode(json.dumps(data, default=str).encode()).decode()
            data_assignment = (
                f"import base64 as _b64, json as _json\n"
                f"raw_data_json = _json.loads(_b64.b64decode({data_b64!r}).decode())\n"
            )
            code = data_assignment + code
            logger.info(f"✅ Prepended data to code via base64 ({len(data_b64)} chars encoded)")
        else:
            logger.warning(
                "⚠️  No data provided to _execute_code - raw_data_json will not be defined!"
            )

        try:
            async with httpx.AsyncClient(timeout=60.0) as client:
                response = await client.post(f"{CODE_EXECUTOR_URL}/execute", json={"code": code})
                response.raise_for_status()
                return response.json()

        except httpx.HTTPError as e:
            logger.error(f"Code executor service error: {e}")
            raise Exception(f"Failed to execute code: {str(e)}")

    async def _fix_code(
        self,
        code: str,
        error: str,
        user_query: str,
        sensor_metadata: Optional[Dict[str, Dict[str, str]]] = None,
        data_filename: str = _DEFAULT_DATA_FILE,
    ) -> str:
        """Attempt to fix code based on error"""

        metadata_context = ""
        if sensor_metadata:
            metadata_context = "\n\nSensor Metadata (UUID to label mapping):\n"
            for uuid, meta in sensor_metadata.items():
                metadata_context += f"  - UUID: {uuid} → Label: {meta['label']}\n"
            metadata_context += "\nREMEMBER: Use actual UUID values from the 'uuid' column for filtering, not sensor names.\n"

        fix_prompt = f"""The following Python code produced an error:

Code:
```python
{code}
```

Error:
{error}

Original request: {user_query}
Data File: /app/outputs/data/{data_filename}
{metadata_context}

IMPORTANT CONTEXT:
- A variable named 'raw_data_json' (a Python dict, already parsed — NOT a JSON string) will be automatically provided before your code runs.
- Structure: {{"data": [{{"timestamp": "...", "uuid": "...", "value": ...}}, ...]}}
- Access records directly: raw_data_json["data"] gives a list of dicts.
- Do NOT call json.loads() or bytes() on raw_data_json — it is already a parsed Python dict.
- Do NOT define or mock 'raw_data_json' yourself - it is already provided.
- If you see NameError for 'raw_data_json', the issue is elsewhere, not a missing definition.

Fix the code to resolve the error. Common issues:
- Import errors: Check if library is imported
- Data type mismatches: Convert types appropriately  
- Missing variables: Initialize before use (except raw_data_json which is pre-defined)
- Index errors: Check bounds
- Syntax errors: Fix Python syntax
- Using sensor names instead of UUID values for filtering
- Incorrect data structure assumptions

Respond with ONLY the corrected Python code, wrapped in ```python blocks."""

        import time as _t

        _t0 = _t.time()
        logger.info("[analytics] REPAIR attempt — fix prompt %d chars", len(fix_prompt))
        response = await llm_manager.generate(fix_prompt, task_type=TaskType.ANALYTICS)
        logger.info("[analytics] repair generated in %.1fs", _t.time() - _t0)
        fixed_code = extract_code_from_llm_response(response)

        logger.info(f"Fixed code:\n{fixed_code}")
        return fixed_code

    @staticmethod
    def _declared_figures_note(state: Any) -> str:
        """What the BUILDING MODEL declares for this turn's space, or ``''`` (BUG-953).

        The narration is otherwise blind to it. The declared figure is resolved in the
        dialogue node and stated by the response node, both of which run outside this agent,
        so an analytics answer composed in between had no way to know a number it must not
        contradict already existed — and wrote "The maximum occupancy of Room 2.15 … is 30.00
        people" two lines under "has a design occupancy of 40 people".

        Read defensively on purpose. The bus payload is owned elsewhere and is being changed;
        an unexpected shape must cost the answer a hint, never the answer.
        """
        try:
            payload = (getattr(state, "intermediate_results", None) or {}).get("design_occupancy")
            if not isinstance(payload, dict):
                return ""
            space = str(payload.get("space") or "").strip()
            declared = payload.get("declarations")
            if not space or not isinstance(declared, dict) or not declared:
                return ""
            figures = ", ".join(
                f"{str(prop).rsplit('#', 1)[-1].rsplit('/', 1)[-1]} = {value}"
                for prop, value in declared.items()
            )
        except Exception:  # pragma: no cover - a hint must never cost the answer
            return ""
        conflicted = bool(payload.get("conflicted"))
        note = (
            f"\nDECLARED FOR THIS SPACE BY THE BUILDING MODEL (not measured, and already "
            f"stated in this answer): {space} — {figures}.\n"
            "That is the answer to a question asking for a declared capacity, limit or design "
            "figure. Nothing you compute from readings may restate, replace or contradict it: "
            "a maximum over readings is the highest value observed, never this.\n"
        )
        if conflicted:
            note += (
                "The model declares MORE THAN ONE of these and does not say which is "
                "authoritative. Do not choose between them and do not offer a reading as the "
                "tie-break.\n"
            )
        return note

    async def _format_analysis(
        self,
        result: Dict[str, Any],
        user_query: str,
        sensor_metadata: Dict[str, Dict[str, str]] = None,
        rows: Optional[List[Dict[str, Any]]] = None,
        declared: str = "",
        window: Optional[Tuple[str, str]] = None,
        tz_name: Optional[str] = None,
    ) -> str:
        """Format analysis results into natural language.

        ``declared`` is ``_declared_figures_note``'s output — what the building model states
        for this space, so a computed extreme cannot be offered in its place (BUG-953).

        ``window``/``tz_name`` are the period actually resolved for this fetch (BUG-1451) —
        this method has no ``state``, so the caller resolves them once and passes them through,
        letting an energy total's coverage be checked against what was asked for.
        """

        if not result.get("success"):
            # Return the pre-formatted user-friendly message if available, otherwise a generic one
            user_msg = result.get("formatted_response") or (
                "I wasn't able to complete the analysis. Please try rephrasing your question "
                "or ask about a different time period or sensor."
            )
            return user_msg, []

        output = result.get("output", "")

        # Check for plot generation (base64 inline or legacy file-based)
        import re

        plot_markdown = ""
        media = []
        image_url = None
        inline_src = None  # data: URI used for the inline markdown (renders cross-origin)

        # PLOT_BASE64 — image data encoded directly in stdout by code-executor
        b64_match = re.search(r"PLOT_BASE64: ([A-Za-z0-9+/=]+)", output)
        if b64_match:
            import base64
            import os

            b64_data = b64_match.group(1)

            # Guard: blank/empty figures produce a very small base64 string (< 6 KB decoded).
            # A real plot is typically 30-300 KB.  Skip tiny/blank images.
            _decoded_bytes = base64.b64decode(b64_data)
            if len(_decoded_bytes) < 6000:
                logger.warning(
                    f"Discarding likely-blank plot ({len(_decoded_bytes)} bytes < 6 KB threshold)"
                )
                output = output.replace(b64_match.group(0), "")
            else:
                # Inline data URI is the reliable way to render in the chat UI —
                # the file-server is a different origin (:8080) than Open WebUI,
                # so a cross-origin <img> can be blocked by CSP.  We still save
                # the file (for the media payload / external consumers).
                inline_src = f"data:image/png;base64,{b64_data}"
                # Save PNG to /app/outputs/ so it's also served via the file-server /static/ mount
                plot_filename = f"plot_{datetime.now().strftime('%Y%m%d_%H%M%S_%f')}.png"
                plot_path = f"/app/outputs/{plot_filename}"
                try:
                    os.makedirs("/app/outputs", exist_ok=True)
                    with open(plot_path, "wb") as f:
                        f.write(_decoded_bytes)
                    static_base = settings.STATIC_BASE_URL.rstrip("/")
                    image_url = f"{static_base}/static/{plot_filename}"
                    logger.info(f"Saved plot to {plot_path}, serving at {image_url}")
                except Exception as e:
                    logger.warning(f"Could not save plot file: {e} — using inline data URI only")
                    image_url = inline_src
                output = output.replace(b64_match.group(0), "")

        # Legacy fallback: PLOT_GENERATED with filename
        elif re.search(r"PLOT_GENERATED: ([\w\.-]+)", output):
            plot_match = re.search(r"PLOT_GENERATED: ([\w\.-]+)", output)
            filename = plot_match.group(1)
            static_base = settings.STATIC_BASE_URL.rstrip("/")
            image_url = f"{static_base}/static/{filename}"
            output = output.replace(plot_match.group(0), "")

        if image_url:
            # Use the file-server URL (Open WebUI's markdown renderer does NOT
            # display data: URIs — it prints them as raw text).
            plot_markdown = f"\n\n![Analysis Plot]({image_url})"

            # Remove the marker from output to clean it up for LLM
        if image_url:
            media.append(
                {
                    "type": "image",
                    "url": image_url,
                }
            )

        # PER-FLOOR FIGURES COMPUTED IN CODE when the series span floors (BUG-537). The
        # narrator then gets two lines instead of one per sensor, and quotes them instead of
        # averaging 64 lines itself; the per-sensor block and the sandbox output are cut to a
        # size that no longer dominates the prompt.
        group_summary = None
        try:
            from orchestrator.services.series_summary import summarise_groups

            group_summary = summarise_groups(rows or [], sensor_metadata or {}, key="floor")
        except Exception as _gs_err:  # never cost the answer
            logger.debug(f"[analytics] per-floor summary skipped: {_gs_err}")

        # A NARRATION PROMPT THAT OVERFLOWS THE CONTEXT LOSES ITS QUESTION. A model with a 16k-token
        # window, handed 250 sensor lines and their 30k-character output, sees only the tail of the
        # prompt (Ollama drops from the front). Measured 2026-09-18: 64,436 characters, answered with
        # a developer ticket id and then with "I'm ready to help". Past this many series the
        # per-sensor block is replaced by an overview computed in code, exactly as the per-floor
        # branch above does for series that span floors (BUG-537).
        _MAX_SENSOR_LINES = 40
        overview = None
        if not group_summary and sensor_metadata and len(sensor_metadata) > _MAX_SENSOR_LINES:
            try:
                from orchestrator.services.series_summary import (
                    summarise_latest_overview,
                )

                overview = summarise_latest_overview(rows or [], sensor_metadata or {})
            except Exception as _ov_err:  # never cost the answer
                logger.debug(f"[analytics] latest overview skipped: {_ov_err}")

        # Build sensor context for natural language generation
        sensor_context = ""
        if group_summary:
            sensor_context = "\n\n" + group_summary + "\n"
            output = str(output or "")[:1500]
        elif overview:
            sensor_context = "\n\n" + overview + "\n"
            output = str(output or "")[:1500]
        elif sensor_metadata:
            sensor_context = "\n\nSensor Information:\n"
            # Never list more series than fit: an unbounded listing is how the prompt overflowed.
            for uuid, meta in list(sensor_metadata.items())[:_MAX_SENSOR_LINES]:
                unit = meta.get("unit", "")
                kind = meta.get("kind", "")
                unit_note = f" (unit: {unit})" if unit else ""
                kind_note = f" [{kind}]" if kind else ""
                sensor_context += f"  - UUID {uuid} is '{meta['label']}'{kind_note}{unit_note}\n"
            if len(sensor_metadata) > _MAX_SENSOR_LINES:
                sensor_context += (
                    f"  - …and {len(sensor_metadata) - _MAX_SENSOR_LINES} more sensors not listed\n"
                )
                # The output would have named every one of them; cut it to the same order of size.
                output = str(output or "")[:6000]
            sensor_context += "\nIMPORTANT: Use the human-readable sensor names (labels) in your response, NOT UUIDs. Include units when available.\n"

        # A TOTAL IS COMPUTED IN CODE, NOT NARRATED. The default stats template has no total, so
        # "How much electricity did the building use yesterday?" was answered with the sum of the
        # six LATEST readings (17.08 kWh) over a fetched day of 144. Only energy series in units
        # that may be summed are totalled; anything else gets no block and behaves as before.
        try:
            from orchestrator.services.series_summary import (
                asks_for_a_total,
                summarise_energy_totals,
            )

            if asks_for_a_total(user_query):
                # BUG-1451: `window`/`tz_name` are the period actually resolved for this
                # fetch (`analyze()` computes them -- named-day bounds, BUG-1437, or
                # whatever the sql node left on the bus -- and passes them through, since
                # this method has no `state`). Checking coverage against them is what lets
                # a partial-day sum stop being headlined as the day's total.
                _energy_totals = summarise_energy_totals(
                    rows or [], sensor_metadata or {}, window=window, tz_name=tz_name
                )
                if _energy_totals:
                    sensor_context = "\n\n" + _energy_totals + "\n" + sensor_context
        except Exception as _et_err:  # never cost the answer
            logger.debug(f"[analytics] energy totals skipped: {_et_err}")

        # Generate natural language summary
        viz_note = (
            "A time-series chart has been generated and will be shown below the text."
            if image_url
            else "No chart was generated for this query."
        )

        # Add sustainability/compliance context if relevant keywords present
        _q_lower = user_query.lower()
        compliance_hint = ""
        # "Is it TOO HUMID in room 2.52 today?" asks for a judgement against a comfort band, and
        # with no band supplied the answer could only list statistics and stop (BUG-1574).
        # "is that normal for an office?" asks the same judgement (BUG-1610): with no band it got
        # CO2 statistics and no answer. 3 of 4,060 bank questions take this shape.
        _asks_comfort_judgement = bool(
            _re_future.search(
                r"\btoo\s+(?:humid|hot|warm|cold|cool|chilly|dry|damp|stuffy|muggy)\b"
                r"|\b(?:un)?healthy\b"
                r"|\b(?:is|are)\s+(?:that|this|it|these|those|they|the\s+[\w.\-]+(?:\s+[\w.\-]+)?)"
                r"\s+(?:normal|typical|acceptable|reasonable)\b"
                r"|\bnormal\s+for\s+(?:an?|the|this)\b",
                _q_lower,
            )
        )
        if _asks_comfort_judgement or any(
            kw in _q_lower
            for kw in [
                "ashrae",
                "well",
                "breeam",
                "iso 50001",
                "leed",
                "compliance",
                "standard",
                "threshold",
                "limit",
                "comfort",
                "esg",
                "carbon",
                "emission",
                "sustainability",
                "energy target",
                "kpi",
            ]
        ):
            compliance_hint = """
Sustainability/Compliance Context:
- ASHRAE 55 thermal comfort: temperature 20–26°C, humidity 20–60%RH
- ASHRAE 62.1 air quality: CO₂ < 1100 ppm, PM2.5 < 35 µg/m³, TVOC < 500 ppb
- WELL v2 air quality: CO₂ < 1000 ppm, PM2.5 < 15 µg/m³, humidity 30–60%RH
- BREEAM Hea 02 (indoor air quality): CO₂ < 1000 ppm
- EN 15251 Category II: temperature 20–25°C (heating), 23–26°C (cooling)
- ISO 50001: track energy baseline, targets, and continual improvement
When findings violate a standard, clearly state which standard and by how much.
Use ✅ for compliant, ⚠️ for borderline, ❌ for non-compliant.
"""

        # BUG-582: with no reference values supplied, items 2-3 invited the model to supply its
        # own. Rehearsed 3x, "average CO2 on each floor" cited "WHO's recommended indoor
        # threshold of 1,000 ppm" (WHO publishes no such figure), "which floor is warmest" gave
        # a different "standard comfort range" each run (21-25, 22-25, 20-24 °C), and an energy
        # answer invented "a typical threshold of 300 kWh per floor". A number with no source is
        # a fabrication however plausible. Standards may be named only when they are supplied.
        # ONE FIGURE HAS NOTHING TO BE COMPARED WITH (BUG-1605). "What was the peak noise in room
        # 2.13?" produced one line, "Max: 62.80 dB", and the comparison rule below made the model
        # write "That value is also the lowest recorded ... giving a spread of 0 dB".
        _stat_lines = re.findall(
            r"^\s*(?:max|maximum|min|minimum|mean|average|avg|median|sum|total|count|peak)\b"
            r"[^:\n]*:\s*-?\d",
            str(output or ""),
            flags=re.IGNORECASE | re.MULTILINE,
        )
        _single_figure = len(sensor_metadata or {}) <= 1 and len(_stat_lines) == 1
        if compliance_hint:
            context_rules = (
                "2. Provides context against the reference values listed above ONLY — name the "
                "standard a value is compared with, and never cite one that is not listed\n"
                "3. Uses ✅/⚠️/❌ status icons only for a comparison against those listed values"
            )
        elif _single_figure:
            context_rules = (
                "2. There is ONE figure. Report it with its unit and the window it covers; do NOT "
                "call it the lowest, the highest of several, or a spread, and do NOT name any "
                "standard, comfort range or threshold\n"
                "3. Uses no ✅/⚠️/❌ compliance icons"
            )
        else:
            context_rules = (
                "2. Provides context by comparing the figures with EACH OTHER (highest, lowest, "
                "spread). No reference values were supplied: do NOT name any standard, guideline, "
                "organisation, comfort range or threshold, and do NOT call a value compliant, "
                "normal or typical\n"
                "3. Uses no ✅/⚠️/❌ compliance icons"
            )
        # BUG-832: every answer used to be told to end with a recommendation, so a 0.2 C spread got
        # "audit the HVAC airflow" and a humidity spread got "increase ventilation". Advice is
        # written only when the question asks for it (`asks_for_advice`).
        try:
            from orchestrator.services.narration_validators import asks_for_advice

            _advice_asked = asks_for_advice(user_query)
        except Exception:  # pragma: no cover - wording must never cost the answer
            _advice_asked = False
        advice_rule = (
            "5. Ends with ONE concrete recommendation that follows from the figures above"
            if _advice_asked
            else "5. Ends with the finding itself. Gives NO recommendation, audit, calibration "
            "check, alert threshold or next step: the question did not ask for advice"
        )
        # A FUTURE QUESTION ANSWERED FROM PAST READINGS IS NOT A FORECAST (BUG-1545). "Will floor 3
        # be warmer than floor 4 tomorrow?" was answered "**Floor 3 will be warmer than Floor 4
        # tomorrow.**" from two past means 0.1 C apart. No forecast was computed on this path.
        future_rule = ""
        if _FUTURE_ASK_RE.search(user_query or ""):
            future_rule = (
                "\n12. The question asks about a FUTURE time, and these are PAST readings: no "
                "forecast was made. Open by saying so in one short clause, report what the readings "
                "show, and NEVER state what will happen, will be, or is going to be."
            )
        summary_prompt = f"""You are an expert building analytics assistant. Convert this sensor data analysis into a professional, factual response.

User Query: {user_query}

Analysis Output:
{output}
{sensor_context}
{declared}{compliance_hint}
Visualization status: {viz_note}

Generate a response that:
1. Opens with the key finding (the single most important number or status) — bold it. If two or more items share the top value at the precision you report, say they are TIED and name all of them
{context_rules}
4. Includes specific numbers with units
{advice_rule}
6. Uses human-readable sensor names (from Sensor Information above), NOT UUIDs
7. Is concise — 3–6 sentences for simple queries, up to 10 for complex ones
8. Does NOT include caveats like "I cannot provide" or "data not shown" — if data was analysed, report it
9. Reports ONLY the property that was measured. A value of one property is not evidence about
   another: a commissioned or design duty is not an operating schedule, a runtime is not a
   setpoint, a flow is not a temperature, and the NUMBER OF SENSORS or records you were given
   is not a measurement of what they observe. A reading from a sensor whose job is to count
   (people in a room, vehicles, bin fill) IS a measurement of that count: report it.
   If the question asks about a property these figures do not carry, say which property they
   do carry and stop (BUG-606)
10. Is internally consistent: the item you name as highest or lowest must be the highest or
   lowest figure you list, every comparison you state must hold for the numbers you give, and
   every count or average you state must match the items you list beside it. A difference
   between two paired readings (entering and leaving, supply and return) is taken at the SAME
   instant; never subtract one series' minimum from the other's maximum and call it a difference
11. AN EXTREME OF A SERIES IS AN OBSERVED VALUE, NEVER A DECLARED ONE (BUG-953). A maximum,
   minimum or peak worked out from readings is the highest or lowest value RECORDED in the
   window you were given. It is never the capacity, rating, limit, permitted maximum or design
   figure of a room, a floor or a piece of equipment: those are DECLARED in the building model
   and are a different quantity that happens to read the same. Write "the highest count
   observed" or "the highest value recorded" and name the window — never "the maximum
   occupancy of room X is …". If the question asked for a declared figure and these readings
   do not carry it, do NOT open with a reading as the answer: say the readings show what was
   observed, report it as an observation, and do not restate or contradict any declared figure
   already given in this answer. Measured failures: "The maximum occupancy recorded for this
   room is 30.00 people", four lines under "has a design occupancy of 40 people"; and "The
   design occupancy for Room 5.01 is **30 people**", where 30 was the highest reading{future_rule}

Response:"""

        # WHAT THE NARRATION ACTUALLY COSTS. Without this, a slow answer cannot be told
        # apart from a large prompt — and a prompt that grows with the BUILDING rather
        # than the question is how a 45,573-character SQL prompt reached a 16k context
        # and returned nothing at all (BUG-474).
        logger.info(
            "[analytics] narration prompt %d chars (output %d, %d sensor line(s))",
            len(summary_prompt),
            len(str(output or "")),
            len(sensor_metadata or {}),
        )
        try:
            summary = await llm_manager.generate(summary_prompt, task_type=TaskType.ANALYTICS)
            # The model may not add a year the output, the question or the window does not hold
            # (2026-10-11: "27 September 2023" for a week of 2026).
            from orchestrator.services.narration_validators import correct_unwritten_years

            summary = correct_unwritten_years(summary.strip(), [str(output), user_query], window)
            return summary + plot_markdown, media
        except Exception:
            return f"Analysis complete. Output:\n{output}" + plot_markdown, media
