# AETHER — Local AI setup (Windows 11, PowerShell)

Do these steps **after** the code update. Nothing here changes your Python environment or Windows PATH.

**Not yet tested by me on Windows.** I could only test on Linux, with a *fake* llama-server (see `DUAL_BRAIN_REPORT.md`).
The commands below follow the official download pages, but you are the first to run them on your laptop — if any step
prints an error, copy the error text to me.

## What you need to know first
* **No new Python packages and no new Conda environment.** The local AI is a separate program (`llama-server.exe`)
  that AETHER starts and stops by itself. Keep using the same Miniconda environment you use today (Python 3.12.9).
* Two downloads: llama.cpp (a few dozen MB) and the model (about **2.4 GB**). You need roughly **4 GB of free RAM** while it runs
  and about 3 GB of disk. Your 16 GB laptop is fine.
* **Put the local-AI folder outside OneDrive.** Your project is on `OneDrive\Desktop`; a 2.4 GB model there would be uploaded to the cloud.
  This guide uses `C:\AETHER_LocalAI`.
* It runs on the **CPU** (your EliteBook has no dedicated GPU). Expect slow-but-usable answers: a few words per second, and the very first
  message after loading is the slowest. This is an estimate — I have not measured it on your machine.

---

> Use **one PowerShell window for Steps 1 – 4**: the variables (`$proj`, `$ai`, …) are shared between them.

## Step 1 — Update the code (keeps your `.env`, `data\`, `logs\`, `backups\` untouched)

Download `AETHER_SYSTEM_v2.1_dualbrain.zip` to your Downloads folder, then in PowerShell:

```powershell
$proj = "C:\Users\ML\OneDrive\Desktop\COAL\AETHER_SYSTEM_v2.1\AETHER_SYSTEM"
$zip  = "$HOME\Downloads\AETHER_SYSTEM_v2.1_dualbrain.zip"
$tmp  = "$env:TEMP\aether_update"
Remove-Item $tmp -Recurse -Force -ErrorAction SilentlyContinue
Expand-Archive $zip $tmp
$new  = "$tmp\AETHER_SYSTEM_v2.1\AETHER_SYSTEM"

# 1) back up the files that will be replaced (a new timestamped folder; nothing is overwritten)
$stamp  = Get-Date -Format "yyyyMMdd_HHmmss"
$bk     = "$proj\backups\before_dualbrain_$stamp"
$files  = @("brain.py","core.py","env_loader.py","interface.py","main.py","command_registry.py",".env.example",
            "tests\test_help_commands.py")
New-Item -ItemType Directory "$bk\tests" -Force | Out-Null
foreach ($f in $files) { if (Test-Path "$proj\$f") { Copy-Item "$proj\$f" "$bk\$f" } }

# 2) copy the changed and new files (code, tests and docs only)
$copy = $files + @("local_llm.py","LOCAL_AI_SETUP.md","DUAL_BRAIN_REPORT.md",
                   "tests\test_dual_brain.py","tests\test_local_llm.py","tests\test_gui_ai_modes.py","tests\fake_llama_server.py")
foreach ($f in $copy) { Copy-Item "$new\$f" "$proj\$f" -Force }
"Updated $($copy.Count) files. Backup: $bk"
```

## Step 2 — Create the local-AI folders

```powershell
$ai = "C:\AETHER_LocalAI"
New-Item -ItemType Directory "$ai\models","$ai\llama.cpp" -Force | Out-Null
```

Tell AETHER where it is (this **adds one line** to the end of your `.env`; your keys are not touched):

```powershell
Add-Content "$proj\.env" "`nAETHER_LOCAL_AI_DIR=C:\AETHER_LocalAI"
```

## Step 3 — Download llama.cpp (the engine)

```powershell
$rel   = Invoke-RestMethod "https://api.github.com/repos/ggml-org/llama.cpp/releases/latest"
$asset = $rel.assets | Where-Object { $_.name -like "llama-*-bin-win-cpu-x64.zip" } | Select-Object -First 1
if (-not $asset) { "No matching file found — open https://github.com/ggml-org/llama.cpp/releases in a browser, download the file named llama-bXXXX-bin-win-cpu-x64.zip, and unzip it into $ai\llama.cpp" }
else {
  "Downloading $($asset.name)  ($([math]::Round($asset.size/1MB,1)) MB)"
  curl.exe -L -o "$env:TEMP\$($asset.name)" $asset.browser_download_url
  Expand-Archive "$env:TEMP\$($asset.name)" "$ai\llama.cpp" -Force
  Get-ChildItem "$ai\llama.cpp" -Recurse | Unblock-File
}
$exe = (Get-ChildItem "$ai\llama.cpp" -Recurse -Filter llama-server.exe | Select-Object -First 1).FullName
$exe
& $exe --version
```
You should see a version line. (`Unblock-File` removes Windows' "downloaded from the internet" mark so it will start without a prompt.)

## Step 4 — Download the model (about 2.4 GB)

I use **Qwen3-4B-Instruct-2507** (Apache-2.0, good at English/Urdu/Roman Urdu for its size, and it does not print "thinking" text).
Do **not** use the plain "Qwen3-4B" files: that is the older "thinking" model and is a poor fit for AETHER's tool calls.

```powershell
curl.exe -L -C - -o "$ai\models\Qwen3-4B-Instruct-2507-Q4_K_M.gguf" `
  "https://huggingface.co/unsloth/Qwen3-4B-Instruct-2507-GGUF/resolve/main/Qwen3-4B-Instruct-2507-Q4_K_M.gguf"
"{0:N2} GB" -f ((Get-Item "$ai\models\Qwen3-4B-Instruct-2507-Q4_K_M.gguf").Length / 1GB)
```
* The size line should be **about 2.3 – 2.6 GB**. If it shows a few KB, the file name was wrong (it is an error page):
  delete it, open <https://huggingface.co/unsloth/Qwen3-4B-Instruct-2507-GGUF> → *Files and versions*, click the **Q4_K_M** file's download
  arrow, and save it into `C:\AETHER_LocalAI\models`. The exact file name does not matter: AETHER uses any `.gguf` it finds there.
* I could not confirm the exact file name from here, which is why this fallback exists.
* If the download is interrupted, run the same `curl.exe` line again; `-C -` resumes it.

## Step 5 — Check what AETHER finds (loads nothing)

```powershell
cd $proj
python local_llm.py --check
```
Expected: `Model : FOUND …` and `Engine : FOUND …`. If something says `MISSING`, the message tells you which folder it looked in.

## Step 6 — First real test of the local AI

```powershell
python local_llm.py --chat "Pakistan ki capital kya hai? Roman Urdu mein 2 lines likho."
```
You will see `[loading]` then `[ready]` (the first load can take from several seconds to about a minute), then the model's reply.
**This is the first moment the local AI is really tested.** Please send me the output, including how long it took.

## Step 7 — Run AETHER's test-suite on Windows

```powershell
python -m unittest discover -s tests -v
```
Expected: about **291 tests, OK, 0 skipped** (the GUI test should run on Windows). These tests use a *fake* llama-server, so they check
AETHER's plumbing, not the model. Send me any failure text.

## Step 8 — Launch AETHER

Open PowerShell, activate the **same** Miniconda environment you already use, then:

```powershell
conda env list                      # shows your environments (the one you use today has a * )
conda activate <your-environment>   # replace with its name
cd "C:\Users\ML\OneDrive\Desktop\COAL\AETHER_SYSTEM_v2.1\AETHER_SYSTEM"
python main.py                      # GUI + voice
```
Text-only: `python main.py --text`. In the GUI sidebar pick **AUTO**, **ONLINE** or **OFFLINE** under "AI brain".
Typed or spoken alternatives: `ai status`, `set ai mode to offline`, `set ai mode to auto`.

---

## The three modes in one minute
| Mode | What answers | Internet needed |
|---|---|---|
| **AUTO** (default) | Cloud AI first; if it is missing/fails/times out, the local AI takes over automatically | only for the cloud part |
| **ONLINE** | Cloud AI only. If it is down you get a clear message — the local AI is never used | yes |
| **OFFLINE** | Local AI only; no cloud call is ever made | no (for the AI brain) |

Your mode choice is saved and remembered after restart. Your normal commands ("open chrome", "check my pc health", backups, security…) work in every mode.
While the local AI is `OFFLINE`/`AUTO`-fallback, clear commands run **instantly through the rule engine** and only open-ended questions go to the model.

## Tuning (optional, in your `.env`)
```
AETHER_LOCAL_THREADS=4            # try your number of physical cores
AETHER_LOCAL_CONTEXT_SIZE=4096    # less RAM and a bit faster; the minimum that works with AETHER's prompt
AETHER_LOCAL_MAX_TOKENS=300       # shorter replies finish sooner
AETHER_LOCAL_IDLE_UNLOAD_MINUTES=10   # free the ~4 GB of RAM when idle
```

## If something goes wrong
| Symptom | What it means / what to do |
|---|---|
| Status: *OFFLINE — Local model not found* | No `.gguf` in `C:\AETHER_LocalAI\models`. Re-do Step 4, then `python local_llm.py --check`. |
| *Local engine (llama-server) not found* | Re-do Step 3. The file `llama-server.exe` must be somewhere under `C:\AETHER_LocalAI\llama.cpp`. |
| *Local AI error: llama-server exited while loading …* | The message ends with the engine's own error. Most often: the file is incomplete (check its size) or the llama.cpp build is too old for the model — download the latest llama.cpp (Step 3). Details: `logs\llama_server.log`. |
| *Loading the model took longer than …* | Slow disk/CPU. Add `AETHER_LOCAL_LOAD_TIMEOUT=600` to `.env`. |
| Replies are very slow | Normal on CPU. Use the tuning lines above; commands still run instantly. |
| Replies are cut off or "context too small" | Raise `AETHER_LOCAL_CONTEXT_SIZE` (8192 default) or `AETHER_LOCAL_MAX_TOKENS`. |
| Check for a leftover engine after a crash | `Get-Process llama-server -ErrorAction SilentlyContinue` — AETHER also cleans up its own stale engine at the next start. To stop one by hand: `Stop-Process -Name llama-server`. |

## Removing it
Delete `C:\AETHER_LocalAI` and the `AETHER_LOCAL_AI_DIR=` line from `.env`. Nothing else was changed.
