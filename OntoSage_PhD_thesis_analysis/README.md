# Figures and tables of the PhD thesis made from data

The code and data that make the figures and tables the thesis draws from data. The figures and tables of the three
reproduced articles come from the articles; for the OntoSage+ article, see `../OntoSage_IMWUT_supplementary/`.

| In the thesis | File the script writes | Script |
|---|---|---|
| Figure 3.2, points of the building model by group and floor | `generated/fig_points.pdf` | `analysis/02_testbed.py` |
| Figure 3.3, the testbed's data by kind | `generated/fig_datakinds.pdf` | `analysis/04_data_inventory.py` |
| Table 6.1, the kinds of request the study's questions reached | `generated/tab_capabilities_used.tex` | `analysis/05_capabilities_used.py` |
| Table E.1, the data used in the papers and in the thesis | `generated/tab_alldata.tex` | `analysis/04_data_inventory.py` |
| Table E.2, the data stores of the study version | `generated/tab_stores.tex` | `analysis/04_data_inventory.py` |

## Run

With Python 3.10, from this folder:

    pip install -r requirements.txt
    python analysis/02_testbed.py
    python analysis/04_data_inventory.py
    python analysis/05_capabilities_used.py

`04_data_inventory.py` reads files that `02_testbed.py` writes, so run them in this order. Each script checks its
counts against the values printed in the OntoSage+ article and writes nothing if one differs. The tables are LaTeX;
the values they print through `\tv`, `\sv`, `\pv` and `\fv` are in `generated/numbers_*.tex` and `data/`.

## Data

- `data/study_version/`: the graph of the version used in the study (GraphDB export, checked against its SHA-256),
  the commit of tag `v3.0-study`, and three files of that tag (`bldg1/database_registry.yaml`, `bldg1/feeds.yaml`,
  `bldg1/bldg1_events_publish_map.json`).
- `data/article_values/`: the values printed in the OntoSage+ article as submitted.
- `data/study/`: the study's questions, check records and final labels, as released in
  `../OntoSage_IMWUT_supplementary/08_Data/post_development_study/`.
- `data/thesis_data_inventory.csv`: the datasets of the papers, one row each.
- `data/numbers_paper_facts.tex`: the values quoted from the review, the OntoSage paper and Talking Buildings.
