# Windows support

OptMem ships as a single native `memo.exe` binary for Windows `x86_64` (x86-64-v3/AVX2), with no Python or ONNX Runtime installation required.

## Install and usage

Download `optmem-windows-x86_64.zip` from GitHub Releases, verify its SHA-256 against `SHA256SUMS.txt`, extract `memo.exe` to `%USERPROFILE%\.optmem\memo.exe`, and run:

```bat
%USERPROFILE%\.optmem\memo.exe init
```

Cross-process locking uses Blood's `std.sys.Fs.with_lock` (`LockFileEx` on Windows).
The SQLite FTS5 cache and pure-Blood BERT encoder are compiled into `memo.exe`.

## Orders on stdin

`memo` prints the commands it gives an agent as a quoted POSIX heredoc (`memo note - <<'MEMO'`), so nothing in a memory line can run in the shell.
Git Bash runs those commands as printed.
PowerShell cannot parse a heredoc, so pass the line as one single-quoted argument instead of `-`:

```powershell
memo.exe note 'one memory line'
memo.exe nap 0-1 'one summary line'
```

## Build and test on Windows

Requires Blood 0.0.22, Clang 16+, `lld-link`, Visual Studio Build Tools, and the Windows SDK:

```powershell
blood pkg fetch
blood load .
blood build --release -o target\memo.exe
python test.py --bin target\memo.exe
```

In `test.py`, POSIX permission checks (`chmod 0` / read-only directories) are skipped on Windows because `chmod` only sets the read-only attribute.
