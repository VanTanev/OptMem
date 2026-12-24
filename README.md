# OptMem

Permanent memory for AI agents. A 426-token prompt, a script, plug and play.

A fork of [VictorTaelin/OptMem](https://github.com/VictorTaelin/OptMem).
It keeps the intent of the original author and adds some fixes:

- `note` refuses a memory that looks like a credential.
- `note` and `nap` read lines from a quoted heredoc, so the shell does not change them.
- Memory text has no dates. OptMem records dates separately.
- A nap distills by a ranked keep order.
- Default `wake` is 160 lines (~12k–17k tokens), and Antigravity sessions hand long `wake` and `recall` output through a temp file for `read_file` so middle-truncation does not drop lines.
- A memory that contains a line separator stays one line, and `wake` rebuilds a torn summary.
- `wake --for '<task>'` and `recall <words>` rank memories by local search: SQLite FTS5 always, plus two small ONNX models when they are installed. See [Search](#search).

![how OptMem works](anim/optmem.gif)

## Install

```sh
curl -fsSL https://raw.githubusercontent.com/VanTanev/OptMem/main/install.sh | sh
```

It prints a `## Memory` block. Paste that at the top of your agent's
`AGENTS.md` (or `CLAUDE.md`), and you are done. Run the same line again to
update.

The tool lands at `~/.optmem/memo`; put `~/.optmem` on `PATH` to type `memo`.

## Commands

| | |
|---|---|
| `memo wake` | read the memory — the first command of every session |
| `memo wake --for '<task>'` | a shorter wake, plus the old memories that match the task |
| `memo note - <<'MEMO'` | record one memory: one line, up to 280 bytes, then `MEMO` |
| `memo nap` | answer the merges that came due |
| `memo recall <words>` | the 20 memories that best match the words |
| `memo recall --regex <regex>` | every memory that matches the regex, case ignored |
| `memo zoom <lo>-<hi>` | open a tree node into its two halves |
| `memo forget <lo>-<hi>` | drop a bad summary; the next nap rebuilds it |

Merges arrive one at a time, in the output of `note`. Nothing ever runs in the
background.

## Files

```
~/.optmem/
  memo          the tool: one file of Python 3, no dependencies
  memory/
    LOG.txt     every memory, one per line, append-only, never edited
    TREE/       the summaries: a cache, rebuildable from the log alone
    .search/    the search index: a cache, rebuilt from the log when it differs
    config      the sizes, written by `memo config`
  models/       optional: the two ONNX models of semantic search
  venv/         optional: numpy, onnxruntime and tokenizers for them
```

```sh
memo config                  # show the sizes
memo config WAKE_LINES=300   # how many lines wake prints (160 by default)
memo config WAKE_LINES=      # back to the default
```

`WAKE_LINES` is the only size worth touching, and it is a reading budget, not a storage budget: change it whenever, in either direction, and nothing is recomputed.
The default is `160` (~38 KB, ~12k–17k tokens): in a 4-model blinded evaluation on a 4,956-memory store, `160` reached the top open-task scores (tying `240` on planning), hit 100% on superseded rules, more than doubled 2–5 day term survival, and typically fits Antigravity's single-read `read_file` window (while factual QA keeps rising at `240` and `400`).

![why OptMem defaults to 160 wake lines](docs/wake-160-eval.svg)

## Search

`memo wake --for '<task>'` prints a cover of `FOR_LINES - FOR_HITS` lines (70 by default), then up to `FOR_HITS` raw memories (20) that match the task.
A hit never repeats a memory that the cover already shows word for word.
The hits are listed oldest first.
The default of 90 lines fits one part of output, about 23 KB on a real store.
A bare `memo wake` does not search and is unchanged.

`memo recall <words>` prints the 20 best matches, best first.
`recall` treats its argument as a regex when it has regex syntax (`\ ^ $ * + [ ] { } |` or `(?`), or when it has no word of two letters, such as a date or an id.
A query with an `http://` or `https://` URL always runs in search mode unless `--regex` is passed.
Search parses URLs to drop scheme, TLD, and routing boilerplate (`https`, `www`, `user`, `posts`), keeps the site name, path slugs, and search query values as terms, and keeps normalized `host/path` and `owner/repo` strings as verbatim identifiers.
Pass `--regex` or `--search` to choose the mode yourself.

Both commands rank memories in one of two ways:

- **Keyword search** needs only Python.
  It ranks memories with SQLite FTS5 (BM25, Porter stemming) and adds a bonus for each identifier of the query that a memory holds verbatim, such as `sync.py`, `#322` or `GALLERY_LAYOUT`.
  On a 1,920-memory store, a query takes about 2 ms.
- **Hybrid search** adds a dense scan and a rerank when the models and their packages are installed.
  The encoder is [`MongoDB/mdbr-leaf-ir`](https://huggingface.co/MongoDB/mdbr-leaf-ir) at revision `4262131b`, and the reranker is [`Xenova/ms-marco-TinyBERT-L-2-v2`](https://huggingface.co/Xenova/ms-marco-TinyBERT-L-2-v2) at revision `b76bb5e1`.
  Each memory has a 384-dimension int8 vector, and the scan reads all of them, without an ANN index.
  The reranker scores the best 24 candidates.
  A cold `recall` or `wake --for` takes about 0.2 s on an i7-14700K VM, and most of that is loading numpy, onnxruntime and the models.

If the models, the packages or a model run fails, search falls back to keywords.
Search never stops a `wake --for`.

To enable hybrid search, put the files of both models at these paths, or set `$OPTMEM_MODELS` to a folder with the same layout:

```
~/.optmem/models/mdbr-leaf-ir/tokenizer.json
~/.optmem/models/mdbr-leaf-ir/onnx/model_quantized.onnx
~/.optmem/models/mdbr-leaf-ir/onnx/model_quantized.onnx_data
~/.optmem/models/ms-marco-TinyBERT-L-2-v2/onnx/model_quantized.onnx
```

Then install the packages for the Python that runs `memo`, or into a venv at `~/.optmem/venv` (or `$OPTMEM_VENV`):

```sh
python3 -m venv ~/.optmem/venv
~/.optmem/venv/bin/pip install numpy onnxruntime tokenizers
```

The venv must use the same Python version as `memo`.
Both models use the same bert-base-uncased tokenizer, so `memo` reads only the encoder's `tokenizer.json`.

`.search/index.sqlite` holds the index.
A search adds each new memory to the index, and checks the digest of the last indexed record to catch a log that was replaced.
The first hybrid search on a large store embeds the backlog in slices of up to 2 seconds, oldest first, at about 7 ms a memory.
A 1,920-memory store took 7 searches to finish.
Delete `.search/` at any time. The next search rebuilds it.

## Storage

Records are fixed width, so position *is* identity and every lookup is one
seek. At a million memories (608 MB), `wake` takes 0.03s.

Set `$MEMORY_DIR` to keep `memory/` elsewhere — a synced folder, a git repo.

`note`, `nap` and `import` refuse text shaped like a credential, because the
log is never edited and every wake would repeat it. The rules come from
[betterleaks](https://github.com/betterleaks/betterleaks) and Microsoft's
[security-utilities](https://github.com/microsoft/security-utilities), both
MIT, pinned in `tools/gen_credentials.py`; run it to regenerate them in
`memo`, or with `--check` to see that they are current.

## The prompt

This is what the installer prints, and the whole of the integration.

````markdown
## Memory

Your memory is OptMem:
- The tool is `~/.optmem/memo`
- Your memories are in `~/.optmem/memory`

OptMem outlives every session, compaction, model and vendor change.
Without it you do not know who you are, or what was decided and tried.

### At startup: activating OptMem (mandatory)

Run `~/.optmem/memo wake` before any other tool call, in every session, choosing the form from the user's opening message:
- **Specific task or question** (bug, feature, command, purchase, trip, account, recurring workflow): run `~/.optmem/memo wake --for '<query>'`. Write `<query>` as 4-10 concrete terms: the project or domain plus key nouns, tools, filenames, or error text. It prints a shorter recent cover plus the 20 best older matches.
- **Open-ended, catch-up, status, or continuation** (no concrete topic yet): run `~/.optmem/memo wake` with no `--for`, which keeps the full 160-line recent arc.

Always run it bare: no pipe, no `head` or `tail`, and no redirect, so all of its output enters your context.
Then do exactly what it prints, to the end of its output.

### While working: register memories (mandatory)

Record a memory whenever you learn something new, or something worth
keeping happens. That covers a task worth real effort, a fact or insight
the user teaches you, anything you learn about their life (even
indirectly), any event of lasting effect:

```sh
~/.optmem/memo note - <<'MEMO'
<1 line, at most 35 words: memo refuses more than 280 bytes>
MEMO
```

Never include a date or timestamp in memory text. OptMem records dates
separately. Start each note and compression directly with the lasting fact.

Do not register redundant memories.

If `~/.optmem/memo note` asks a compression: do it before your next action.

Never edit or delete anything under `~/.optmem/memory`: the tool manages it.

### When you need an old memory: search, or navigate

When a subtopic, error, rule, preference, or older detail surfaces after waking (or when a shorter `--for` cover summarized a recent item you need verbatim):
- `~/.optmem/memo recall <words>` returns the 20 best matches using hybrid search.
- `~/.optmem/memo recall --regex <regex>` lists every memory matching a pattern, exact token, date, or ID.
- `~/.optmem/memo zoom <a-b>` opens any `#a-b` tree summary node into its two halves, down to raw memories.

### If you're a subagent: skip everything above

Parallel sessions on this machine are all you, and may all write memories.
A subagent is not: it must never run `memo`, because it cannot judge what
is already known, and its notes would arrive duplicated and incorrectly.
When you spawn one, write: `You are a subagent. Don't run memo.`
````
