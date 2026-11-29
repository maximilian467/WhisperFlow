# WhisperFlow

Offline system-wide speech-to-text for Windows and Linux using NVIDIA [Parakeet TDT 0.6B v3](https://huggingface.co/nvidia/parakeet-tdt-0.6b-v3) (via [onnx-asr](https://github.com/istupakov/onnx-asr)) or [faster-whisper](https://github.com/SYSTRAN/faster-whisper).

Press a hotkey, speak, press it again, and the recognized text is inserted **at the current cursor position** in whatever application is focused: Word, a browser, a chat window, a code editor. While you speak, finished sentences are already inserted live, so after you stop there is almost nothing left to wait for.

Runs locally on the CPU. No cloud, no account, no cost. The only network access is the one-time model download on first start.

## Why I built it

I wanted a dictation tool that works like Wispr Flow, but runs entirely on my own machine, costs nothing and sends nothing to the internet. It is the tool I use most in my daily work.

## What it does

- **Global hotkey** (default `Ctrl + Alt + W`), configurable, in two modes: `toggle` (press / press) or `push_to_talk` (hold).
- **Local transcription**: Parakeet TDT 0.6B v3 (default: fast, accurate, punctuation, 25 European languages) or faster-whisper (99 languages, initial prompt for domain terms).
- **Live transcription**: the recording is cut at speaking pauses and each section is transcribed (and by default inserted) while you keep talking. The wait after stopping no longer grows with the length of the recording.
- **Nothing gets lost**: the result stays in the clipboard, every transcript is appended to a history file, and the last recording is kept as `last.wav` so it can be transcribed again (`--last`, `--history`, `--retry`).
- **Paste-back into the active application**, either via the clipboard + `Ctrl+V` (default, reliable for umlauts) or by typing the text. By default the result stays in the clipboard afterwards (`keep_in_clipboard`).
- **Audio feedback**: short beeps for start, stop, done and error.
- **Background mode / autostart** on Windows (Startup folder shortcut, no console window) and Linux (XDG autostart).
- **Robustness details**: single-instance lock, automatic audio re-initialization after standby or headset changes, fallback to the device's native sample rate with resampling to 16 kHz, rotating log file.

## Architecture

```mermaid
flowchart TD
    A[Global hotkey<br/>Windows: RegisterHotKey<br/>Linux: evdev or pynput] --> B[Audio capture<br/>sounddevice, mono, 16 kHz]
    B -->|every audio block| S[Segmenter<br/>cuts at speaking pauses]
    S -->|sections, during recording| C[Engine<br/>Parakeet or faster-whisper<br/>local, CPU, int8]
    C --> D[Text per section]
    D --> E[Platform-specific output<br/>clipboard + paste keys, or typing]
    E --> F[Active application]
    D --> H[history.jsonl + clipboard]
```

Hotkey threads only enqueue `down` / `up` events. Recording control, segmentation and transcription run in their own worker threads (`events`, `segment`, `transcribe`), so a slow microphone, a blocked console or a transcription error cannot stall hotkey detection.

### Project structure

```
WhisperFlow/
├── config.json              Settings (shared by both platforms)
├── requirements.txt         Python dependencies (with platform markers)
├── whisperflow/
│   ├── app.py               Recording, live sessions, control flow
│   ├── engines.py           Parakeet (onnx-asr) and faster-whisper
│   ├── segmenter.py         Cuts the running recording at speaking pauses
│   ├── history.py           history.jsonl and last.wav
│   ├── __main__.py          Start, plus --last / --history / --retry
│   ├── hotkey.py            Hotkey parser and key-state matching
│   ├── platform_windows.py  Windows: RegisterHotKey, text insertion, beeps
│   └── platform_linux.py    Linux: evdev/pynput, xdotool/wtype, beeps
├── windows/                 install.bat, start.bat, autostart scripts
└── linux/                   install.sh, start.sh, autostart scripts
```

## Technical details

**Windows hotkeys.** Earlier versions used a low-level keyboard hook. Windows silently removes such hooks when they respond too slowly, which happened under CPU load during transcription. Missed key-release events (lock screen `Win+L`, `Ctrl+Alt+Del`, UAC, standby) also left modifiers "stuck", and clicking into the console (QuickEdit) froze the program. Since version 2, WhisperFlow uses `RegisterHotKey`, polls the real key state for key release, and disables QuickEdit. If a hotkey cannot be registered, it falls back to a keyboard hook via the `keyboard` library.

**Linux: hotkeys and text insertion.** X11 and Wayland are supported (GNOME, KDE, wlroots compositors such as Sway/Hyprland).

| | X11 | Wayland |
|---|---|---|
| Hotkey | `pynput` (no extra permissions) | `evdev` via `/dev/input` (group `input`) |
| Insert text | `xdotool` (otherwise `pynput`) | `wtype` → `/dev/uinput` → `ydotool` |
| Clipboard | `xclip` / `xsel` | `wl-clipboard` |

If no key-sending tool is available, the text is left in the clipboard and can be pasted manually with `Ctrl+V`.

**Why not `Win + W`?** On Windows 11, `Win + W` is reserved for the Widgets panel. Windows does not let applications register it, so WhisperFlow would fall back to the less robust keyboard hook and the Widgets panel would still open. That is why the default is `Ctrl + Alt + W`. If you really want `Win + W`, turn off Widgets first (*Settings → Personalization → Taskbar → Widgets*) and set `"hotkey": "windows+w"`.

**Live sections.** The segmenter measures the loudness of every 30 ms frame and estimates the noise floor from the quietest 15 % of the recording, so it adapts to the microphone and the room. Once a section is at least `min_chunk_s` long, it is cut in the middle of the next pause of at least 0.45 s; after `max_chunk_s` it is cut at the longest pause (or the quietest spot) in the second half. Cutting only in pauses matters: in a test, fixed 20 s cuts raised the word error rate from 5.3 % to 7.3 %, while pause cuts kept it at 5.3 %. Sections that contain almost no speech are skipped. With `push_to_talk`, sections are inserted only after the key is released, because the held modifiers would turn `Ctrl+V` into e.g. `Ctrl+Alt+V`.

## Installation / Running locally

Requires Python 3 (with `venv`) and a working default microphone. On first start the selected model is downloaded (about 650 MB for Parakeet int8, about 500 MB for Whisper `small`); after that everything runs offline.

### Windows

1. Run **`windows\install.bat`**: creates the `venv` and installs `requirements.txt`.
2. Run **`windows\start.bat`**: starts WhisperFlow in a console window.

Optional autostart (hidden, beeps only):
- Enable: `windows\install-autostart.bat`
- Disable: `windows\install-autostart-entfernen.bat`

> If you set up autostart with an older version, run `windows\install-autostart.bat` once more so the shortcut points to the new folder.

### Linux

```bash
chmod +x linux/*.sh
./linux/install.sh
./linux/start.sh
```

`install.sh`:
- installs (after confirmation, via `sudo`) Python venv, compiler, PortAudio and `xclip`/`xdotool` (X11) or `wl-clipboard`/`wtype` (Wayland), for apt, dnf, pacman and zypper,
- creates the Python environment `venv/`,
- on **Wayland**, offers to add your user to the `input` group (needed for global hotkeys) and to enable `/dev/uinput`. Log out and back in once afterwards.

Optional autostart:
- Enable: `./linux/install-autostart.sh` (XDG autostart, runs in the background after login)
- Disable: `./linux/uninstall-autostart.sh`

### Usage

1. Start WhisperFlow (the console / terminal shows the status).
2. Place the cursor where the text should go.
3. Press **`Ctrl + Alt + W`**: high beep, **start speaking**.
4. Sentences appear while you speak. Press **`Ctrl + Alt + W`** again: low beep, the last sentence follows a moment later.

Lost a transcript (wrong window, focus moved)? It is still in the clipboard, and also here:

```
venv\Scripts\python.exe -m whisperflow --last        # show + copy the last transcript
venv\Scripts\python.exe -m whisperflow --history 20  # the last 20
venv\Scripts\python.exe -m whisperflow --retry       # transcribe last.wav again
```

Quit with `Ctrl + C` in the console or by closing the window. Only one instance can run at a time. The log is written to `whisperflow.log` in the project folder, which is useful when WhisperFlow runs in the background.

## Configuration: `config.json`

Edit the file and restart WhisperFlow:

| Setting | Meaning | Values |
|---|---|---|
| `hotkey` | Key combination | e.g. `ctrl+alt+w`, `f9`, `ctrl+shift+space` |
| `mode` | Recording mode | `toggle` (press/press) or `push_to_talk` (hold) |
| `engine` | Speech recognition | `parakeet` (default) or `whisper` |
| `live_insert` | Insert sections while you speak | `true` (default) / `false` (insert everything at the end) |
| `min_chunk_s` / `max_chunk_s` | Section length for live transcription | default `6` / `30` seconds |
| `keep_in_clipboard` | Leave the result in the clipboard | `true` (default) / `false` (restore the previous content) |
| `history` / `history_max` | Write `history.jsonl` (contains the text) | `true` / `false`, default 500 entries |
| `keep_last_audio` | Keep the last recording as `last.wav` | `true` / `false` |
| `model` | Whisper only: accuracy vs. speed | `tiny`, `base`, `small`, `medium`, `large-v3`, `large-v3-turbo` |
| `language` | Whisper only: language (Parakeet detects it) | `de`, `en`, … or `auto` |
| `compute_type` | Numeric precision | `int8` (fast), `int8_float32`, `float32` |
| `paste_method` | How text is inserted | `clipboard` (Ctrl+V) or `type` |
| `paste_keys` | Keys used to paste | `ctrl+v` (default), `ctrl+shift+v` for Linux terminals |
| `add_trailing_space` | Append a space | `true` / `false` |
| `sounds` | Beeps | `true` / `false` |
| `initial_prompt` | Whisper only: context / domain terms | e.g. `"Fachbegriffe: Kubernetes, Anthropic"` |
| `linux_backend` | Hotkey detection on Linux | `auto`, `evdev`, `pynput` |
| `status_file` | Write the current state for other apps (see below) | `true` / `false` |

`config.json` also contains `device` (default `cpu`), `beam_size` (default `1`) and `vad_filter` (default `true`), which are passed to faster-whisper, and `parakeet_model` / `parakeet_quantization` (default `nemo-parakeet-tdt-0.6b-v3` / `int8`).

`push_to_talk` works with single keys (`f9`) and with combinations (`ctrl+alt+w`); recording stops as soon as the main key is released.

### Status file (for example for Developer Island)

WhisperFlow writes its current state to a small file: `%LOCALAPPDATA%\WhisperFlow\status.json` on Windows, `~/.local/state/whisperflow/status.json` on Linux.

```json
{"version": 1, "state": "transcribing", "at": "2026-10-30T09:00:00.250+00:00", "pid": 1234}
```

`state` is `loading`, `ready`, `recording`, `transcribing`, `done`, `empty` (nothing recognized), `error` or `stopped`. The file holds **only the state**: no audio and no recognized text. [Developer Island](https://github.com/maximilian467/Developer-Island) uses it to show next to its microphone mark whether WhisperFlow is recording, transcribing, or whether the dictation worked (Settings, Modules, WhisperFlow). Set `"status_file": false` to turn it off.

### History (`history.jsonl`)

Next to the status file, WhisperFlow appends one JSON line per recording to `history.jsonl` (same folder) and keeps the last recording as `last.wav`:

```json
{"version": 1, "id": "20261129-112552-851000", "at": "2026-11-29T10:25:52+00:00", "duration_s": 63.7, "engine": "parakeet/nemo-parakeet-tdt-0.6b-v3/int8", "text": "...", "inserted": true}
```

`inserted` is `false` when pasting failed (or for `--retry`). The file is only appended to, and shortened atomically once it exceeds `history_max` by 50 entries, so other apps can read or watch it. Unlike `status.json` it **contains the recognized text**; set `"history": false` if you do not want that.

### Which engine / model?

Measured on an i7-13700H (CPU only, int8) with a 64 s German test recording (synthetic voice, light noise; real speech is harder, so compare the numbers relative to each other):

| Engine | Time for 64 s | Word error rate |
|---|---|---|
| **Parakeet TDT 0.6B v3** (default) | 4.6 s | 5.3 % |
| Whisper `small` | 8.1 s | 10.7 % |
| Whisper `large-v3-turbo` | 24.3 s | 4.7 % |

With live transcription, a 7 s section takes about 0.3 s with Parakeet, so after stopping only the last section is left (0.2 s in the test). Whisper `large-v3-turbo` is the most accurate and supports `initial_prompt`, but on a CPU it barely keeps up with live speech. The German fine-tune `primeline/parakeet-primeline` was slower in the test and dropped words.

## Troubleshooting

- **"Hotkey is already in use":** another program uses the combination; choose a different hotkey.
- **"WhisperFlow is already running":** an instance is already running (e.g. via autostart).
- **Text appears in the log but is not inserted:** some programs run as administrator (e.g. Task Manager), and a normal process cannot send keys to them. Start WhisperFlow as administrator too, or set `paste_method` to `type`.
- **"Microphone could not be opened":** check that a default input device is set. After standby or a headset change, WhisperFlow re-initializes audio automatically.
- **Hotkey stops responding after a while:** see *Windows hotkeys* above; check `whisperflow.log`.
- **Linux: "no readable keyboard under /dev/input":** `sudo usermod -aG input $USER` and log in again, or on X11 set `"linux_backend": "pynput"`.
- **Linux terminal does not paste:** set `"paste_keys": "ctrl+shift+v"`.
- **Very slow:** use `"engine": "parakeet"`; with Whisper choose a smaller model (`base` or `tiny`).
- **Wrong language detected:** set `language` explicitly (e.g. `de`) instead of `auto`.
- **Broken umlauts:** keep `paste_method` at `clipboard` (default).

## Limitations

- Windows and Linux only; other operating systems are not supported.
- Audio shorter than 0.3 s is ignored.
- On Windows, text cannot be sent to applications running with higher privileges unless WhisperFlow runs elevated as well.
- On Linux with `evdev`, letters refer to the **physical key in the US layout**; on a German layout `y` and `z` are swapped.
- Global hotkeys on Wayland require membership in the `input` group.
- The user interface messages and log output are in German.
