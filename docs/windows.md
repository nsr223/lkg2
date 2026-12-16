# Running LKG 2.0 on Windows, step by step

This guide sets up the Q&A service on a Windows computer and runs the three scenarios (model alone, with article
search, with search and the graph). Type the commands in **PowerShell** (Start menu → "PowerShell"). Lines starting
with `#` are comments; you don't type them.

## 1. Install the programs (once)

1. **Python 3.11 or newer**: https://www.python.org/downloads/. In the installer, tick **"Add python.exe to PATH"**.
2. **Git**: https://git-scm.com/download/win (the default options are fine).
3. **Ollama** (runs the language models on your computer): https://ollama.com/download. It starts by itself and
   uses an NVIDIA graphics card automatically if there is one.

Close and reopen PowerShell, then check:

```powershell
python --version      # should say 3.11 or higher
git --version
ollama --version
```

## 2. Get LKG 2.0 (once)

Use a new folder, not an older copy of the project:

```powershell
cd D:\
git clone https://github.com/nsr223/lkg2.git lkg2-git
cd D:\lkg2-git
pip install -r server\requirements.txt
```

To update it later: `cd D:\lkg2-git` and `git pull`.

## 3. Get a model (once per model)

```powershell
ollama pull qwen3.5:9b       # or gemma3:12b, or any model from https://ollama.com/library
ollama pull bge-m3           # the model that turns articles into vectors, for search by meaning
```

A 9–12B model needs about 8–10 GB of free memory (graphics card or RAM). Without a graphics card it works, slowly.

## 4. Get the search files (once)

Scenarios 2 and 3 need the search database. **The quickest and safest way is to copy Noah's files** (USB stick or
a shared folder), so your results are comparable with his. Put all of them directly in `D:\lkg2-git`:

| File | What it is | Size |
|---|---|---|
| `search.db` | All articles in force, for search by words, plus the earlier versions of each article | about 1.3 GB |
| `search.vec`, `search.vec.ids`, `search.vec.json` | One vector per article piece, for search by meaning | about 1–2 GB |
| `search.vvec`, `search.vvec.ids`, `search.vvec.json` | The same for earlier versions (search on a past date) | smaller |

The files must keep these names and sit next to each other; you only ever name `search.db`. (The folder
`data\hist` is the article history; it comes with the repository and needs nothing.)

To build them yourself instead (several hours, mostly the vectors):

```powershell
python scripts\build_search.py data\laws.json data\hist - search.db    # about 2 minutes
python scripts\add_versions.py search.db data\hist                      # earlier article versions, 1-2 minutes
python scripts\build_vectors.py search.db --jur es                      # several hours; can be stopped and restarted
python scripts\build_vectors.py search.db --jur es --versions           # about 1 hour
```

(`-` means "consolidated laws only". Noah's database also includes laws with only their original text, so results
can differ slightly from his.)

**Madrid's municipal regulations** (144 ordinances, used for the Cibelex questions) are already inside Noah's
`search.db`, so if you copied his files, skip this. They are only searched when `municipal: true` is set in
`config.yaml` (step 5), so with the default `false` the answers use state and regional law only. To check whether a
database has them: `python -c "import sqlite3; print(sqlite3.connect('search.db').execute(\"SELECT COUNT(*) FROM laws WHERE jur='es-md-mun'\").fetchone()[0])"`
(144 = included, 0 = not). If you built the database yourself, add them once:

```powershell
python scripts\add_madrid.py search.db
python scripts\build_vectors.py search.db --jur es,es-md-mun
```

## 5. Settings (once)

```powershell
copy config.example.yaml config.yaml
notepad config.yaml
```

For runs comparable with the paper, change these lines and save:

```yaml
scenario: plain-llm          # leave it; the test script chooses the scenario for each run
rag:
  municipal: false           # true only while running the Cibelex questions
  graph:
    dated_search: true       # search on a past date
local:
  model: qwen3.5:9b          # the model you pulled
```

Changes to `config.yaml` apply to the next question; you don't need to restart anything.

## 6. Start the service

```powershell
cd D:\lkg2-git
python server\app.py
```

Leave this window open. Open http://localhost:8000 in the browser, go to the Q&A tab, choose a scenario and ask a
question to check it works. `http://localhost:8000/api/qa` should show `"rag_available": true` and
`"search_by_meaning": true`.

## 7. Run the test sets

The four test sets are in the private repository `legal-qa-benchmark` (ask Noah for access). Open a **second**
PowerShell window:

```powershell
cd D:\
git clone https://github.com/nsr223/legal-qa-benchmark.git
cd D:\legal-qa-benchmark
python scripts\run_all.py --model qwen3.5:9b --lkg D:\lkg2-git --limit 2     # quick test: 2 questions per set
python scripts\run_all.py --model qwen3.5:9b --lkg D:\lkg2-git              # everything
```

The script runs every set in the three scenarios and saves the answers in `results\final\<model>\`. It skips the
Cibelex set while `municipal` is `false`; to run it, set `municipal: true` in `config.yaml`, then:

```powershell
python scripts\run_all.py --model qwen3.5:9b --lkg D:\lkg2-git --datasets cibelex
```

and set it back to `false` afterwards. If a run stops (power cut, closed window), type the same command again: it
continues where it stopped.

How long: each answer takes seconds to a minute, depending on the graphics card. The 660 items of set 1 in three
scenarios are about 2,000 answers, so plan a night for it; `--datasets` and `--split dev` run a part.

## If something goes wrong

| Message | What to do |
|---|---|
| `python` is not recognized | Python was installed without "Add to PATH": reinstall it and tick the box |
| The LKG 2.0 server is not running | Start it (step 6) and keep its window open |
| `rag_available: false` | `search.db` is not in `D:\lkg2-git`, or has another name |
| `search_by_meaning: false` | the `search.vec*` files are missing, or Ollama is not running, or `bge-m3` is not pulled |
| Could not reach Ollama | Start Ollama from the Start menu |
| Very slow answers | Normal without a graphics card; try a smaller model to test first |
