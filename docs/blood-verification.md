# Blood invariant verification

Use this guide when changing storage, locking, credential detection, query parsing, SQLite FTS5 indexing, WordPiece tokenization, or BERT inference in OptMem.

## Core OptMem invariants

1. **Byte-exact fixed-width store format.**
   `LOG.txt` uses `LOG_REC = 320` bytes per record (`#<id> YYYY-MM-DD <text>` padded with spaces plus `\n`), and `TREE/<size>` uses `TREE_REC = 288` bytes per record.
   Multi-byte UTF-8 characters are counted in bytes.
   Records are sliced as raw bytes before UTF-8 decoding.
   Stores written by the legacy Python `memo` and the Blood `memo` binary must be interchangeable byte for byte.
2. **Crash-safe append and cross-process locking.**
   Every write (`log_append`, `tree_put`, `tree_drop`) acquires an exclusive lock on `<memory>/.lock` via `std.sys.Fs.with_lock`, truncates any partial trailing record (`len % rec != 0`), appends complete records, and calls `sync`.
   Concurrent `memo note` processes must assign contiguous, unique IDs with zero lost or interleaved records.
3. **Fail-closed credential refusal.**
   `check` rejects empty inputs, multi-line inputs (including Unicode line separators matching Python `str.splitlines()`), inputs over `ENTRY_CHARS` bytes, and any text matching the 300 generated scanner rules or 6 extra rules.
   The 3 PCRE extra rules use fallible `regex.compile_pcre` and search APIs.
   Any regex compile failure or backtracking budget exhaustion refuses the write rather than silently accepting a potential secret.
4. **Disposable search cache and non-blocking wake.**
   `.search/index.sqlite` syncs incrementally from `LOG.txt` by record count and last-record SHA-1 digest.
   Corrupt cache files trigger deletion and rebuild.
   Read-only or locked cache directories fall back to `:memory:`.
   Missing or malformed ONNX model files fall back cleanly to SQLite FTS5 keyword search, and search errors never prevent `memo wake` from waking a session.
5. **WordPiece and BERT numerical parity.**
   Pure-Blood WordPiece tokenization of `mdbr-leaf-ir/tokenizer.json` must match HuggingFace `tokenizers` token IDs across ASCII, Unicode accents, punctuation, CJK, and long truncation (`126` content tokens).
   Pure-Blood 6-layer 384-dim BERT embeddings of `mdbr-leaf-ir/onnx/model_quantized.onnx` must achieve cosine similarity `>= 0.999` against Python `onnxruntime` across real memories.
6. **Zero leaked SQLite handles.**
   Every `Db` and `Stmt` handle is `linear` and consumed via `defer` or explicit close on every normal and error exit path.

## Verification layers

- **Contracts (`requires` / `ensures`)** guard dyadic cover invariants, record alignment, and tensor dimensions.
- **Native Blood tests (`blood test`)** verify cover algebra, record padding/repair, credential rules (positive, negative, entropy, PCRE fail-closed), URL/query tokenization, SQLite FTS5 sync and `:memory:` fallback, WordPiece tokenization, and BERT forward-pass math, plus `pkg/verify` mutation checks (`verify.breaks`) proving invariants catch deliberate faults.
- **Black-box CLI suite (`python3 test.py --bin target/memo`)** drives the compiled executable across every subcommand, error message, config knob, paging boundary, Antigravity handoff, concurrent locking stress, corrupt/read-only cache, and real-model hybrid search.
- **Differential parity check** compares the compiled Blood binary against the reference Python `memo` on identical fixture stores and verifies BERT cosine similarity `>= 0.999` on real memories.

## Running checks

```sh
blood check --all-errors
blood lint
blood test
blood build --release -o target/memo
python3 test.py --bin target/memo
python3 tools/gen_credentials.py --check
```

Report any platform not directly executed (for example macOS or native Windows when running on Linux) as a verification gap.
