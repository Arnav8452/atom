# Atom

A tiny pixel mascot for **Antigravity CLI (`agy`)** that lives in the status line and reacts in real time to what your agent is doing: thinking, typing, running tools, finishing, or getting stuck. It gets visibly annoyed if you insult it, celebrates when you praise it, and falls asleep (`Zzz`) when your model hits its quota, then wakes up when you switch models.

![Atom Lab skin showcase](https://raw.githubusercontent.com/Arnav8452/atom/main/assets/readme_showcase.gif)

This Marketplace plugin installs Atom's **hooks** (`hooks.json` + `atom_hook.py`) and bundles the CLI status line (`atom_status.py` + `atom_cli_setup.py`).

## Activate in the Antigravity CLI (`agy`)

Atom lives in the CLI's status line, right under the prompt. After installing the plugin, run the one-time setup script:

```bash
python3 ~/.gemini/config/plugins/atom/atom_cli_setup.py
```

On Windows: `py -3 %USERPROFILE%\.gemini\config\plugins\atom\atom_cli_setup.py`

Restart `agy`. Atom shows as a one-line bar by default. To switch to the big pixel Atom, type `!` on its own (`agy` shell mode), then `atom-toggle` and Enter. Run `atom-toggle` again to switch back.

Atom never replaces a status line you set up yourself without `--force`. To remove it:

```bash
python3 ~/.gemini/config/plugins/atom/atom_cli_setup.py --uninstall
```

## Desktop app

The Antigravity desktop app does not currently expose an official prompt-bar UI extension point, so this Marketplace plugin only covers the officially supported hooks and CLI `statusLine` integration. The plugin folder also contains the files for Atom's optional, unofficial desktop prompt-bar overlay, but the plugin and its hooks never start it: it runs only if you launch it yourself. See the [GitHub repository](https://github.com/Arnav8452/atom) for how it works and its Terms of Service notes.

## Requirements

- Python 3.8 or newer as `python3` (Windows: the `py` launcher). Nothing else: zero pip dependencies.
- Linux, macOS, or Windows.

## Privacy & Terms of Service

*Unofficial community project, not affiliated with or endorsed by Google.*

- **Officially supported extension points only:** This Marketplace plugin and CLI status line use only documented Antigravity interfaces—[plugin lifecycle hooks](https://antigravity.google/docs/plugins/), the [CLI custom `statusLine` setting](https://antigravity.google/docs/cli/statusline/), and `agy`'s user-triggered `!` shell mode—as permitted under Section 6 of the [Google Antigravity Additional Terms of Service](https://antigravity.google/terms).
- **Zero network / zero runtime modification:** Atom never wraps, patches, proxies, or modifies Antigravity's runtime, never reads or transmits OAuth tokens or credentials, and makes zero network calls.
- **No prompt or account storage:** Atom never stores or prints your `email`, conversation title, file paths, or prompts. It keeps only small local state files (current state, mood, view, and quota status) under `~/.antigravity-atom`. Hooks always fail open (`PreToolUse` writes empty stdout and exits `0`).
- **Marketplace terms:** Use of the Antigravity Marketplace is governed by the [Google Antigravity Additional Terms of Service](https://antigravity.google/terms) (including Section 9 for enterprise accounts).

## More

- Full docs, skins, and CLI guide: https://github.com/Arnav8452/atom/blob/main/CLI.md
- Repository & issue tracker: https://github.com/Arnav8452/atom

Open source under the MIT license. Built by Arnav8452 with contributors from [r/google_antigravity](https://www.reddit.com/r/google_antigravity/).
