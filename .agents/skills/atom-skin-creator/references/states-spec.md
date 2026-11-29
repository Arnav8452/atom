# Atom 19 States

Any character concept, palette, art medium, props, timing, and loop mode (`[0, N-1]` or 3-phase `[lo, hi]`) are valid for local skins. **For upstream repo PRs**, `tests/test_atom_launch.py` and `MAKING_SKINS.md` require all 19 states at `150×120` px, `cols <= 10`, explicit `loop: [lo, hi]`, and exact timing/frames on `dance`, `sad`, and `angry` (noted below). Ideas in the **Creative Intent** column are purely inspiration—interpret each state however fits your companion.

## Base / Ambient (`idle`, `listening`, `closed` exit immediately on new work)

| State | Trigger | Creative Intent |
| --- | --- | --- |
| `idle` | `SessionStart`, `Stop` (**required**) | Calm resting baseline, personality showcase |
| `listening` | User typing in prompt box | Attentive toward the user / prompt bar |
| `watching` | Background task / `swarm_wait` | Vigilant, observing, keeping watch |
| `closed` | 5 min idle or model quota limit | Asleep, curled up, resting, or powered down |

## Work States (`MIN_DWELL_MS = 1200`)

| State | Trigger | Creative Intent |
| --- | --- | --- |
| `thinking` | `PreInvocation` (reasoning) | Deep thought, pondering, brainstorming |
| `typing` | File edit tools + **7 s idle fidget** | Writing, crafting, creating *(smooth entry/exit with `idle`)* |
| `working` | `PostToolUse`, `PostInvocation`, generic tools | Busy, building, active focus |
| `exploring` | Read/search/web/browser (also `reading`) | Investigating, reading, scanning, searching |
| `running` | Shell / terminal commands | Executing commands, sprinting, engine running |
| `delegating` | `invoke_subagent`, `swarm`, `run_workflow` | Coordinating helpers, teamwork, signaling |
| `asking` | `ask_question` | Prompting user for input or clarification |

## Reactions & Moods (`tiltMoodEyes()` skipped on all 8)

| State | Trigger | Creative Intent |
| --- | --- | --- |
| `dance` | Click Atom / Atom Lab hover | Joyful celebration, grooving, showing off *(PRs: exact `40` frames, `loop: [5, 34]`, `65 ms`)* |
| `done` | Turn finished (`Stop`) | Victory, relief, mission accomplished |
| `happy` | User praise ("thanks", "nice work") | Warm affection, delight, gratitude |
| `angry` | Hostility / ALL-CAPS (also turn mood) | Frustrated, fierce, flustered, fiery *(PRs: exact `42` frames, `loop: [6, 35]`)* |
| `sad` | Insults to agent (also turn mood) | Downcast, hurt, gloomy, drooping *(PRs: exact `42` frames, `loop: [6, 35]`)* |
| `error` | Tool error or `Stop (ERROR)` | Startled, glitching, shocked, alert |
| `canceled` | `Stop (USER_CANCELED)` | Abrupt halt, surprised, interrupted |
| `tired` | `Stop (MAX_INVOCATIONS)` / token limit | Exhausted, drained, sleepy effort |
