# Atom

A tiny pixel mascot that lives in Antigravity and reacts in real time to what your agent is doing:
thinking, typing, running tools, finishing, getting stuck. It gets visibly annoyed if you insult it,
dances when you click it, and falls asleep (`Zzz`) when your model hits its quota, then wakes up
when you switch models.

![Atom Lab skin showcase](https://raw.githubusercontent.com/Arnav8452/atom/main/assets/readme_showcase.gif)

This plugin installs Atom's **hooks**: the part that tells Atom what the agent is doing.
To **see** Atom, do the one-time step for where you use Antigravity:

## In the Antigravity CLI (`agy`)

Atom lives in the CLI's status line, under the prompt.

```bash
python3 ~/.gemini/config/plugins/atom/atom_cli_setup.py
```

Restart `agy`. Atom shows as a one-line bar. To switch to the big pixel Atom, type `!` on its own
(shell mode), then `atom-toggle`. Run it again to switch back.

Atom never replaces a status line you set up yourself. To remove it:
`python3 ~/.gemini/config/plugins/atom/atom_cli_setup.py --uninstall`.

## In the Antigravity app

Atom stands on the prompt bar, above the text box. Fully quit Antigravity first (on Windows and
Linux check the system tray; on macOS press `Cmd+Q`), then start it through Atom's launcher:

```bash
python3 ~/.gemini/config/plugins/atom/atom_launch.py
```

On Windows: `py -3 %USERPROFILE%\.gemini\config\plugins\atom\atom_launch.py`

To get a permanent "Antigravity (Atom)" launcher instead of typing that each time, run the installer
(it keeps this Marketplace install and only adds the launcher):

- Linux and macOS: `curl -fsSL https://raw.githubusercontent.com/Arnav8452/atom/main/install.sh | bash`
- Windows (PowerShell): `irm https://raw.githubusercontent.com/Arnav8452/atom/main/install.ps1 | iex`

In the app: **click** Atom to make it dance, **right-click** to open Atom Lab and pick a skin
(Atom V2, Cozy Chibi, base qt., Nobility Outfits), **Alt + click** to move it to the other side.

## Requirements

- Python 3.8 or newer as `python3` (Windows: the `py` launcher). Nothing else: no pip packages.
- Linux, macOS or Windows.

## Privacy

Atom is fully local. It makes no network calls and has no telemetry. It never stores or prints your
prompts, files, paths or account details. It keeps only small state files (current state, mood,
quota status) in `~/.antigravity-atom`. The hooks never block or change a tool call: they write
nothing to the agent and always exit cleanly, even on error.

The app version starts Antigravity with a local-only debugging pipe (no network port on Linux and
macOS) to draw Atom on the prompt bar. It attaches only to Antigravity's own local pages.

## More

Full docs, every state, skins and troubleshooting: https://github.com/Arnav8452/atom
CLI guide: https://github.com/Arnav8452/atom/blob/main/CLI.md

Open source under the MIT license. Built by Arnav8452 with contributors from
[r/google_antigravity](https://www.reddit.com/r/google_antigravity/).
