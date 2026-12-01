# Claude Chat Companion: a tkinter game helper for the Claude CLI (Windows)

![License: MIT](https://img.shields.io/badge/license-MIT-blue)
![Platform: Windows](https://img.shields.io/badge/platform-Windows%2010%2F11-0078D4)
![Python 3](https://img.shields.io/badge/language-Python%203-3776AB)
![UI: tkinter](https://img.shields.io/badge/UI-tkinter-lightgrey)

A small desktop chat window you keep next to a PC game. It drives the local `claude` command-line tool (your Claude subscription login, no API key), can screenshot the game with one hotkey, and answers short, practical questions about quests, puzzles, settings and controls. The interface is in Persian (right-to-left), but Claude answers in whatever language you write.

## Features

- Chat window built with plain tkinter, no browser or Electron.
- Detects a running game by process name and screenshots the monitor that game is on.
- Global hotkey `Ctrl+Shift+Win+S` sends a screenshot of the game to Claude. `Ctrl+V` pastes an image from the clipboard.
- Quick buttons: look at the screen and advise, where do I go next, solve a puzzle, translate the screen to Persian, graphics settings.
- Long-term memory: when you close the chat, a short summary and a trimmed memory file are written to a notes folder (plain Markdown, works with Obsidian). The memory is fed back into the next session.
- Optional per-game guides: put `<Game name>.md` in `<notes_dir>/Games/` and it is added to the prompt.
- Live system stats (CPU, RAM, disk, battery) via `psutil`.
- Optional reader for Hogwarts Legacy `GameUserSettings.ini`, so Claude can see your current graphics settings.

## Requirements

- Windows 10 or 11
- Python 3.10 or newer
- The Claude Code CLI installed and logged in (`claude` on `PATH`)
- `pip install -r requirements.txt` (Pillow, psutil)

## Installation

```
git clone https://github.com/morpheusadam/claude-chat-companion
cd claude-chat-companion
pip install -r requirements.txt
python app.py
```

Use `pythonw app.py` to run without a console window.

## Usage

1. Start the game and the companion.
2. Type a question, or press the hotkey to send a screenshot of the game.
3. Close the window to save the session summary and memory.

## Configuration

Everything works without configuration. To change defaults, copy `config.example.json` to `%LOCALAPPDATA%\ClaudeChat\config.json`:

| Key | Meaning |
|---|---|
| `notes_dir` | Folder for `Memory.md`, `Sessions/` and `Games/` (default: `%LOCALAPPDATA%\ClaudeChat\notes`) |
| `games` | Map of process name to game title, used for detection |
| `hardware` | Text used in the graphics-settings button, for example "my laptop (RTX 4060)" |
| `hogwarts_settings_ini` | Path to `GameUserSettings.ini` if it is not in the default location |

Logs, window position and the generated icon live in `%LOCALAPPDATA%\ClaudeChat\work`.

## How it works

Each message starts `claude -p` with the Sonnet model, hooks and MCP servers disabled, and a system prompt that tells it to give short answers for someone mid-game. Screenshots are resized and sent as images. Replies stream back into the chat view. On exit, a second call produces the summary and updated memory.

## FAQ / Troubleshooting

**Nothing happens when I send a message.** Check that `claude` runs in a terminal and you are logged in. The app looks for it in the npm global folder first, then on `PATH`.

**The hotkey does nothing.** Another program may already hold `Ctrl+Shift+Win+S`. The failure is written to `work/app.log`.

**Persian text looks off.** Install the Vazirmatn font. Without it the app falls back to Segoe UI.

## Contributing

Issues and pull requests are welcome. Keep it dependency-light.

## License

MIT, see [LICENSE](LICENSE).

## Credits

Built on the [Claude Code](https://claude.com/claude-code) CLI, [Pillow](https://python-pillow.org) and [psutil](https://github.com/giampaolo/psutil). Not affiliated with Anthropic.

## فارسی

یک پنجره‌ی چت کوچک کنار بازی که از `claude` نصب‌شده روی سیستم استفاده می‌کند، با یک میان‌بر از صفحه‌ی بازی اسکرین‌شات می‌گیرد و جواب کوتاه و کاربردی می‌دهد. رابط کاربری فارسی است.
