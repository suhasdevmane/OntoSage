# The language model that answers

OntoSage reads a question with a language model, looks the facts up in the building's own graph,
records and readings, and writes the answer with the same model. The model does no arithmetic and
holds no facts about the building, so it can be changed at any time without touching the building's
data. This page says how to choose one, how to connect one, how to run one yourself, and how the
ones we tried did.

**In short**

| You want | Use |
|---|---|
| The best answers we measured | `qwen3.8:27b` on a graphics card with 24 GB |
| The quickest answers, or a card with 16 GB | `gpt-oss:20b` |
| No graphics card | A hosted service, with a key. Questions and what is looked up for them then leave your network |

## Choose a model in the console

Sign in to the console (`http://127.0.0.1:3001`) and open **AI & Models**. The page names the model
that answers now, the one that stands in for it, and every model that is set up.

**Add one**

1. Press **+ Add a model** and choose where it is. The address of a known service is filled in.
2. Paste the key. For a hosted service the form links to the page where a key is made.
3. Press **List its models** and pick one, or type its name.
4. Set **Questions at once** to the number of requests the model's server works on together. More
   than that only makes people wait where they cannot see it.
5. Press **Try it**. OntoSage reaches the service, has the model write a word, has it call a lookup,
   and has it answer from what the lookup gave. All four steps have to pass.
6. Press **Save**.

**Change to it.** Press **Use this one** on its card, then restart the service when the page offers
it. The restart took 48 and 81 seconds when we timed it. **Change back** the same way: the other
model keeps its card, its address and its key.

**A stand-in.** Press **Let it stand in** on a second model. It answers whenever the chosen one
cannot be reached, keeps failing, or has no credit left, and the chosen one takes over again when it
is back. Choose a model on another machine or from another company; a stand-in on the same
server goes down with it.

A key is written to `.env` on the server and never shown again. The page is told only that there is
one. The console's audit log records who changed the model.

## Where a model can come from

OntoSage speaks one protocol to all of them: chat completions, made by OpenAI and taken over by the
others. The list is [`config/model_services.yaml`](../config/model_services.yaml); a new service is a
new entry there and needs no code.

| Service | Key | Do questions leave your network? | Tried with OntoSage |
|---|---|---|---|
| A model server of your own (Ollama, vLLM, LM Studio, llama.cpp) | if it asks for one | no | with Ollama: yes, measured below |
| Ollama on the same computer or in your network | none | no | yes |
| OpenAI | [make one](https://platform.openai.com/api-keys) | yes | the key and the list of its models only |
| Ollama Cloud | [make one](https://ollama.com/settings/keys) | yes | in August and September 2026, with `gpt-oss:120b`; since then the key and the list only |
| Azure OpenAI | [in your Azure account](https://portal.azure.com) | yes, to your own Azure account | no |
| Google Gemini | [make one](https://aistudio.google.com/apikey) | yes | no |
| Mistral | [make one](https://console.mistral.ai/api-keys) | yes | no |
| Groq | [make one](https://console.groq.com/keys) | yes | no |
| OpenRouter (models of many companies, Claude among them) | [make one](https://openrouter.ai/keys) | yes | no |

**No company's service has been measured with the present way of answering.** Ollama Cloud answered for
OntoSage in the summer, before the model made its own lookups. In December the accounts we had at OpenAI
and Ollama Cloud were without credit: both accepted the key, listed their models, and refused to write.
The others are built from their published protocol. Press **Try it** before you rely on one.

**The services differ in small ways.** Some refuse a temperature, some want `max_completion_tokens`
where others want `max_tokens`. OntoSage does not keep a list of who wants what. When a service
refuses a setting by name, the request is sent again without it, and that is remembered until the
next restart. **Try it** shows what was left out.

**What a hosted service sees.** The question, the conversation so far, and what was looked up to
answer it: room names, readings, and the text of records and documents. Check that your building's
rules allow it. With a model of your own, nothing leaves your network.

**What a model has to be able to do.** Call tools, and read at least 32,000 tokens at a time. A model
that writes well and cannot call a lookup is of no use here; step 3 of **Try it** finds out.

## Run a model on your own computer

For a card with 16 GB or more in the computer that runs OntoSage:

```bash
ollama pull gpt-oss:20b
```

In the console choose **Ollama on this computer or in your network**. The address is already right.

## Run a model on a server of your own

It takes a Linux machine with an NVIDIA card. Install [Ollama](https://ollama.com/download/linux) there, then start
it with four settings and fetch the model (about 20 GB for `qwen3.8:27b`):

```bash
export OLLAMA_HOST=127.0.0.1:18100     # listens on this server only
export OLLAMA_CONTEXT_LENGTH=32768     # how much the model reads at a time
export OLLAMA_NUM_PARALLEL=2           # answers written at once; 4 for gpt-oss:20b
export OLLAMA_KEEP_ALIVE=-1            # the model stays on the card
ollama serve &
ollama pull qwen3.8:27b
```

To have it come back after a restart of the server, give the same four settings to Ollama's own service:
`sudo systemctl edit ollama`, with a line `Environment="NAME=value"` for each under `[Service]`.

**Ollama asks nobody for a key.** So leave it on `127.0.0.1`, and do not open its port to the network.
OntoSage on another machine reaches it in one of two ways:

- **Through SSH, with nothing opened on either machine.** Set `COMPOSE_PROFILES=model-tunnel`,
  `MODEL_TUNNEL_TO=user@server` and `MODEL_TUNNEL_KEY_FILE` in `.env`, run `docker compose up -d`, and give
  `http://model-tunnel:18100/v1` as the address in the console, under **A model server of your own**, without
  a key. Docker keeps the way open and makes it again when it breaks. Use an SSH key that may do nothing but
  reach this one port: `restrict,port-forwarding,permitopen="127.0.0.1:18100"` before the key in the
  server's `authorized_keys`.
- **Behind your own web server with HTTPS.** Let the web server ask for a key, and give its address and the
  key in the console.

vLLM, LM Studio and llama.cpp speak the same protocol. Start them with tool calls switched on, as their own
guides say, and add them in the same way. We have not run OntoSage with them.

Our own server runs Ollama with these settings, behind a small program of ours that asks for a key. That
program is not part of the repository, and nothing here needs it.

**How many people can it serve?** One 24 GB card writes two answers of `qwen3.8:27b` at a time, or four
of `gpt-oss:20b`. Further questions wait their turn and the chat says so. We have not tested it with
many people asking at once.

## The settings behind the page

The page writes these to `.env`. They can be set by hand as well; a restart applies them.

| Setting | What it is |
|---|---|
| `MODEL_PROVIDER` | `hosted` for everything that speaks the OpenAI protocol, `local` for Ollama's own |
| `HOSTED_LLM_BASE_URL`, `HOSTED_LLM_MODEL`, `HOSTED_LLM_API_KEY` | The model in use. For a server that asks for no key, write `no-key-needed` as the key: it may not be empty |
| `HOSTED_LLM_MAX_CONCURRENCY`, `HOSTED_PIPELINE_CONCURRENCY` | Requests, and chat turns, at once |
| `OLLAMA_BASE_URL`, `OLLAMA_MODEL`, `OLLAMA_NUM_CTX` | The same for `local` |
| `SAVED_MODEL_<n>_NAME`, `_SERVICE`, `_URL`, `_MODEL`, `_API_KEY`, `_AT_ONCE` | The models on the page |
| `SAVED_MODEL_STAND_IN` | The number of the one that stands in; empty for none |
| `MODEL_TUNNEL_TO`, `_PORT`, `_KEY_FILE`, `_HOST_KEY` | The way to a model server through SSH |

`cloud` and `openai` are older values of `MODEL_PROVIDER` and still work. The model that finds
documents by meaning is a separate, smaller one; see [CONFIGURATION.md](CONFIGURATION.md).

A new building made with `scripts/new_building.py` on the same computer takes the models over.

## The models we tried

Four open models that fit one 24 GB card were compared on 31 December 2026: the same OntoSage, the same
building, the same kind of card (RTX 4090), 32,768 tokens of context.

### Answers

| | `gpt-oss:20b` | `qwen3.8:27b` | `inkling-2-mini` (26B) | `muse-glimmer-1.5:30b` |
|---|---|---|---|---|
| **New questions, 108 turns:** good | 41 | **86** | 76 | 66 |
| partly right | 47 | 14 | 21 | 12 |
| bad | 20 | **8** | 11 | 30 |
| **Benchmark:** right, where the building holds the answer (131) | 128 | 130 | 129 | 131 |
| right to say that nothing is held (15) | 15 | 15 | 14 | 13 |
| figures invented | 0 | 0 | 1 | 1 |

- The new questions were drawn at random from the ones collected in the survey, and the system had not
  been tuned on them: 60 single questions and 12 conversations of four turns. The four answers to a
  turn were read side by side in a random order.
- The benchmark is scored by a script against answers computed from the building's data. The system
  was developed on these questions, so all four models are near the top and it cannot tell them apart.
- `gpt-oss:20b` was asked again and both models were graded a second time: **56 good against 89 of 108
  (52 % and 82 %)**. Quote this difference, about 30 points, and not the larger one above. Turn by turn,
  41 were good only with Qwen and 8 only with `gpt-oss:20b` (exact paired test, p < 0.0001). That
  Qwen also gives fewer *bad* answers was not shown in the second grading (4 against 11, p = 0.12).
- 19 of the 30 bad answers of `muse-glimmer-1.5:30b` were one fault: "I'll check the records" sent as the
  answer. OntoSage has since learnt to answer such a remark with "then do it"; the model was not
  measured again.

### Speed and size

| | `gpt-oss:20b` | `qwen3.8:27b` | `inkling-2-mini` | `muse-glimmer-1.5:30b` |
|---|---|---|---|---|
| Memory of the card in use | 13 GB | 21.9 GB | 21.9 GB | 20.1 GB |
| Answers written at the same time | 4 | 2 | 2 | 2 |
| Benchmark question, one person asking: half within | 4.0 s | 6.9 s | 5.7 s | not measured |
| 90 % within | 8.6 s | 15.1 s | 15.6 s | not measured |
| Open question: half within (two runs) | 5.3 and 4.3 s | 29.1 and 19.3 s | not measured | not measured |

### What we chose

**`qwen3.8:27b` answers, and `gpt-oss:20b` stands in.** The better answers cost time: about four times the
wait on open questions, and half as many people at once on the same card. The chat shows each lookup
while it runs. Where a quick answer matters more, change to `gpt-oss:20b` on the page.

### Earlier models

Every model that has answered for OntoSage, with what was recorded at the time. The scores of different
rows cannot be compared with each other or with the tables above: the system, the questions and the way
of scoring changed in between.

| When (2026) | Model | Where | What was recorded |
|---|---|---|---|
| to July | `deepseek-r1:32b` | laptop, 16 GB card | About 40 s for a question. Tried again in August: it does not fit the card, and 8 of 8 turns reached the limit of 120 s |
| June and July | `gemma4:26b` | the same laptop | 82.9 % of 240 survey questions passed, mean 17.7 s, 10 of them past 120 s. A quarter of the model lay outside the card |
| from 19 July | `gpt-oss:20b` | the same laptop | 93.3 % of the same 240 passed, mean 3.4 s, none past the limit. It fits the card, and became the standard model |
| August, September | `gpt-oss:120b` | Ollama Cloud | 78.8 % passed on building 2, where `gpt-oss:20b` had 80.6 % of 237. Nothing invented by either. The account's limit of calls in five hours ended the longer runs |
| to 31 December | `gpt-oss:20b` | a server with a graphics card | The model of the study with 30 people |
| from 31 December | `qwen3.8:27b` | a server with a graphics card | The comparison above |

"Passed" was decided by a script and meant that the reply held data or was an honest "that is not held".
It did not check whether the figure was right. That is why the scores of the summer look higher than the
52 % and 82 % above, which a person gave for right and complete answers.

### What these figures do not show

- One person graded, and that person develops the system. The answers were not marked with the
  model's name, but Qwen's style can be recognised.
- One building, closed for a holiday, with generated readings.
- The system's instructions and limits were tuned with `gpt-oss:20b`.
- `inkling-2-mini` and `muse-glimmer-1.5:30b` were graded once.
- The questions have now been seen and cannot be used as new ones again.

The full record, with the rule that was written down before the answers were read, is in
[`tasks/MODEL_COMPARISON_2026-12-31.md`](../tasks/MODEL_COMPARISON_2026-12-31.md).

## When something is wrong

| What you see | What it is |
|---|---|
| "it refused the key" | The key is wrong, or it was withdrawn |
| "the key is right, but the account has no credit left" | Add credit at the service. A stand-in answers in the meantime |
| "nothing answers at its address" | The server is off, the address is wrong, or a VPN is down |
| "it did not answer in time" | The model is being loaded for the first time. Try again after a minute |
| Step 3 of **Try it** fails | The model cannot call tools. Choose another |
| The page says one model is chosen and another answers | The service has not been restarted since |
| The first answer after a restart is slow | We measured 54 s once. The following ones are not |
| `model-tunnel` restarts again and again | `docker compose logs model-tunnel` says why: no server named, no key file, or a key the server does not know |
