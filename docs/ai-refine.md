# Improve with AI

English · [Русский](ai-refine.ru.md)

Speech engines make mistakes a person would not: a product name heard as a Russian-sounding word, a quiet «uh-huh» written as «Thank you.», a name spelled three ways in one call. **Improve with AI** is an optional pass after recognition: a language model reads what the engine heard, line by line, and corrects those mistakes, using your glossary and the names of the people in the call. It is off by default.

- [What it does and does not do](#what-it-does-and-does-not-do)
- [Turn it on](#turn-it-on)
- [Providers and models](#providers-and-models)
- [Second opinion: a second engine](#second-opinion-a-second-engine)
- [Glossary](#glossary)
- [What leaves your computer](#what-leaves-your-computer)
- [What you see](#what-you-see)
- [How long it takes](#how-long-it-takes)
- [How well it works](#how-well-it-works)
- [When it cannot run](#when-it-cannot-run)
- [Commands](#commands)

## What it does and does not do

It does:

- correct words the engine got wrong, terms from your glossary first;
- with a second engine, pick per word what the speaker most likely said from two independent recognitions of the same audio;
- drop a stock phrase the engine invented over a reaction («Thank you.» over an «uh-huh»), and bring back a line the main engine missed when the second one heard speech there.

It does not:

- touch speakers or times. Every line keeps the speaker and the start and end the platform and pleed gave it; only the text of a line can change;
- paraphrase, summarize, translate or add anything. The transcript stays verbatim, fillers included. Each corrected line is checked on its own: when the model's answer has too many words neither engine heard (and that are not in the glossary or the call's names), or is much longer than what was heard, or empties a real sentence, pleed keeps the recognised text for that line;
- ever cost you a transcript. When the model cannot be reached or runs past its time limit, you get the text without AI, with a note saying why ([below](#when-it-cannot-run)).

With the switch on, the transcript is written once, already improved: there is no interim file, and the hooks (run command, webhook) run once, on the final text.

## Turn it on

On the settings page (`pleed settings`): **Transcription → Improve with AI**. That one switch is all; the provider, the model and the second engine are options inside it, the glossary is what it uses. **Check** runs a short built-in sample (not one of your calls) through what you picked and shows what it changed and how long it took.

The switch applies from the next call. To improve a call recorded before, press **Improve** next to it in **Recent calls**: once the switch is on and saved, every call done without AI has that button. While the switch is off, the page offers no **Improve** or **Improve again** (they would send the call's text to a provider the folded card does not show); **What was corrected** and **Undo AI** stay.

## Providers and models

| Provider | What you need | Models | The call's text goes to |
|---|---|---|---|
| Claude Code | the `claude` program, signed in: `npm install -g @anthropic-ai/claude-code`, then run `claude` once in a terminal | Haiku (default; fast and cheap), Sonnet, Opus | Anthropic, under your Claude account |
| Codex | the `codex` program, signed in: `npm install -g @openai/codex`, then run `codex` once | Luna (default), Terra, Sol; reasoning low (default) or medium | OpenAI, under your ChatGPT or OpenAI account |
| OpenAI-compatible API | a service and, for a cloud one, an API key | the service's own list | the service you pick: OpenAI, OpenRouter, or Ollama / LM Studio on this computer (the text then stays here) |
| Your own command | a program that reads the prompt on its standard input and prints the answer (`llm`, `ollama run …`) | part of the command | wherever that program sends it |

- pleed finds `claude` and `codex` itself, also where a background service's short `PATH` would not (`~/.local/bin`, `~/.claude/local`, `/opt/homebrew/bin`, `/usr/local/bin`, and npm's folder in `%APPDATA%` on Windows). When both are found, Claude Code is preselected. If yours is somewhere else: `pleed refine set --claude-path /path/to/claude` (or `--codex-path`).
- Both run in an empty temporary folder with the prompt on standard input. Claude Code runs as `claude -p --model <model> --tools "" --strict-mcp-config --disallowedTools "mcp__*" --no-session-persistence`: no built-in tools and none of your MCP servers, so it can only answer with text, and the call's text is not saved into your Claude Code history. Codex runs as `codex exec --sandbox read-only --ignore-user-config --ephemeral`: it cannot change files or reach the network and loads none of your Codex settings or MCP servers, but the sandbox lets it read files. What either one answers is checked line by line: an answer with too many words nobody in the call said is dropped and the line keeps the recognised text. Codex gets the model you picked explicitly, so it never falls back to an expensive default.
- Codex families are mapped to the newest model of that family Codex offers (`codex debug models`, checked once a day), else to `gpt-6-luna`, `gpt-6.1-terra`, `gpt-6.2-sol`.
- **API keys are bound to a service.** `pleed refine key --for openai` (or `openrouter`, `ollama`, `lmstudio`, or an address) asks for the key with hidden input and keeps it in the system keychain for that one host; pleed sends it to that host only, never to another service you pick later. Without `--for`, the key is for the service in your saved settings. `pleed refine key --for <service> --delete` removes it. `pleed uninstall` removes the keys of the preset services and of the address in your settings; the keychain cannot list the others, so remove a key for an address you no longer use with `pleed refine key --for <address> --delete`.
- A service not in the list, and your own command, are set only in a terminal: `pleed refine set --base-url https://host/v1`, `pleed refine set --command "llm -m my-model"`. The settings page shows them but cannot change them, for the same reason as the hooks: no web page may make pleed run a program or send your calls to an address it chose.

Which model: the cheap ones are enough to correct a transcript. On five Russian work calls, Claude Code Haiku and Codex Luna found as many work terms as a larger model did; a larger model removed more invented lines, measured only on the benchmark script, not through pleed itself ([How well it works](#how-well-it-works)). Luna was a little more accurate on every call, Haiku a little faster and steadier ([How long it takes](#how-long-it-takes)).

## Second opinion: a second engine

**Check against a second engine** (inside the switch) transcribes every line with two engines and gives the model both texts. Two engines make different mistakes, so the model can take each word from the one that got it right. This is the most accurate setup measured, and it roughly doubles the recognition time.

For Russian calls pleed suggests the pair Whisper (`mlx-whisper` or `faster-whisper`) + GigaAM v4, whichever of the two is not your main engine, when the other one is installed. Any engine can be the second one, local or cloud; a cloud second engine sends the audio of each line to its provider, like a cloud main engine ([engines.md](engines.md#cloud-engines)), and uses the key already stored for it.

Without a second engine, the model corrects the one text it has, with the glossary.

Turning the switch off on the settings page also clears the second engine, so calls are recognised once again; turning it back on suggests one again. The second engine runs whenever `refine.second_engine` is set, and only an edit of the settings file sets it with the switch off ([settings.md](settings.md#refine)).

## Glossary

**Settings → Glossary**: the words the AI must spell exactly so (product names, people, jargon). An entry is a term and, optionally, how it tends to be heard:

```text
Fast Sell: fast sell, fastsell
Supreme Values
StarCoins: SC, star coins
```

- The variants are hints for the model, not replacements: pleed never swaps text by a rule, the model decides from the context.
- **Paste a list** on the page, or `pleed glossary import <file>` in a terminal, take lines in this format (blank lines and lines starting with `#` are skipped; a term already there gains the new variants). `pleed glossary export [<file>]` writes the glossary in the same format.
- Limits: a term or a variant is at most 80 characters, at most 20 variants per term. The whole glossary goes into every request, so keep it to the words that matter.
- **Taken for each call automatically**, without being stored in the glossary: your name and aliases, the names of the participants, the calendar event's title and invitees.
- **Suggested**: a word the AI wrote that neither engine heard, in two or more different calls, and that is not in the glossary yet. **Accept** adds it, **Delete** stops suggesting it (deleted suggestions are listed under a fold and can be brought back). Nothing is ever added on its own.

With the switch off, the glossary panel says so and links to the switch: a glossary alone changes nothing.

## What leaves your computer

| With | What is sent | To whom |
|---|---|---|
| Claude Code, Codex, a cloud API | the text of each line as the engines heard it, with the speaker's display name; the glossary; your name, aliases, the participants' names, the calendar event's title and invitees. Never the audio. | Anthropic, OpenAI or the service you picked |
| Ollama, LM Studio, another `localhost` address | the same | nothing leaves this computer |
| Your own command | the same, on its standard input | wherever that program sends it |
| A cloud second engine | the audio of each line | that engine's provider |

The settings page says where the text goes (and the audio, for a cloud second engine) right under the provider, before you save. More in [privacy.md](privacy.md#what-leaves-your-computer).

## What you see

**Recent calls** on the settings page shows a status next to each call:

| Status | Meaning |
|---|---|
| Improving… | recognised, the model is working on it; no file yet |
| AI: 14 corrections | improved; **What was corrected** lists the changed lines |
| Partly by AI: 3 of 9 parts without AI (time limit) | the time limit or an error stopped it part-way; the improved parts are kept, **Improve** finishes the rest |
| Without AI: \<reason\> | the model could not be used; the transcript has the recognised text; **Improve** tries again |
| Without AI (taken back) | you pressed **Undo AI** |
| Without AI | done before the switch was on (or while it was off); **Improve** runs the AI pass on it |

**What was corrected** lists every changed line: speaker, time, the engine's text struck out and the corrected one highlighted, glossary terms marked, added and removed lines included. **Undo AI** rewrites the files from the recognised text; **Improve again** brings the improvement back (the model's earlier answers are reused, nothing is sent again). Both rewrite the output files and run the hooks again, so a hook that copied the text never keeps a stale version.

In the files:

- **Markdown**: one line under the title says what happened: «Refined by AI (haiku via Claude Code), 14 edits», «Partly refined by AI …», or «Without AI: \<reason\>» (in Russian for Russian calls: «Улучшено ИИ (haiku через Claude Code), 14 правок»). The front matter has a `refine:` block (`status`, `provider`, `model`, `edits`).
- **JSON**: top-level `refine` (`status`: `refined`, `partial`, `fallback` or `reverted`; `provider`, `model`, `edits`, `guarded` lines whose answer was refused, `chunks`, `chunks_done`, `reason`); per segment `text` (final), `hypotheses` (what each engine heard, by engine name) and `refined` (whether the AI changed this line).
- **SRT, WebVTT, plain text**: the final text.
- **Webhook**: the payload has `refined: true` when the text is (wholly or partly) improved, `false` otherwise ([settings.md](settings.md#hooks)).

With the switch off the transcript text is as before: no header line in Markdown. The JSON and the webhook carry the new fields empty (`refine: null`, `hypotheses: null`, `refined: false`, `second_engine: ""`).

## How long it takes

The model reads the call in parts of 45 lines, one after another. Measured on five Russian work calls (M2 Pro, 7 hours of call time), per hour of call:

| | Time per hour of call |
|---|---|
| The AI pass, Claude Code Haiku | 5½–8 minutes, about 7 on average |
| The AI pass, Codex Luna (low) | 5½–10 minutes, about 8 on average (a request Codex leaves hanging is given up after 3 minutes and asked again) |
| A second engine (local) | about as long again as the main engine's recognition (GigaAM v4 + Whisper turbo: about 8 minutes for both on a one-hour call) |

The transcript appears when both are done: for a one-hour call with GigaAM v4, Whisper turbo as the second engine and Haiku, about 14 minutes of processing, which starts 2 minutes after the call ends.

The whole pass has one limit, 30 minutes by default (`refine.timeout_s`): past it the improved parts are kept and the rest stays as recognised. If pleed stops or the computer restarts during the pass, it continues where it stopped: recognition is not redone and the parts already answered are not asked again.

## How well it works

Measured on five Russian work calls (6.8 hours of speech, M2 Pro), with GigaAM v4 as the main engine, Whisper large-v3-turbo as the second and a 55-term glossary, against Fireflies' transcripts of the same calls (Fireflies makes its own mistakes and drops fillers, so compare the rows, not the absolute numbers):

| Transcript | Word error rate vs Fireflies | Work terms (StarPets, MM2, Fast Sell…) found where Fireflies has them | Lines where Fireflies has no speech of that person |
|---|---|---|---|
| Without AI: Whisper turbo alone | 18.8% | 93% | 318 |
| Without AI: GigaAM v4 alone | 19.6% | 88% | 328 |
| Improve with AI, Claude Code Haiku | 19.0% | 98% | 313 |
| Improve with AI, Codex Luna (low) | 18.6% | 98% | 293 |

So the gain is mostly in terms and names, not in the overall error rate: the AI pass fixes them («мангла» → «MM2», «строккоинов» → «старкоинов», «Suprem Values» → «Supreme Values»), keeps GigaAM's literal wording where Whisper smooths it, and removes words the engines invented over silence or reactions. A larger model did somewhat better in the benchmark script, which sends the same prompt but not through pleed itself (Claude Sonnet: 18.5%, 98%, 248); the rows above went through pleed. It is not measured yet on other languages or with cloud engines.

## When it cannot run

The call is never marked failed because of the AI pass. Its status says why, in a few words:

| Reason | What to do |
|---|---|
| Claude Code is not logged in / Codex is not logged in | run `claude` (or `codex`) once in a terminal and sign in, then **Improve** |
| program or address not found | install the program, or set where it is: `pleed refine set --claude-path …` / `--codex-path …` / `--base-url …` |
| key rejected | store the key again: `pleed refine key --for <service>` |
| usage limit reached | wait for your plan's limit to reset or pick another provider |
| no connection / did not answer in time | check the connection, then **Improve** |
| unreadable answer | pick another model |
| time limit | **Improve** finishes the parts left; for long calls raise `refine.timeout_s` |

A permanent problem (not logged in, no program, bad key, limit reached) stops the pass at the first part, without retrying. The program's or service's own message is kept in `refine.log` in the call's session folder ([where](privacy.md#what-is-stored-where)). `pleed refine status` shows what is set and what would stop it; `pleed refine test` runs the sample from the terminal.

## Commands

| Command | What it does |
|---|---|
| `pleed refine status` | on or off, provider and model, where the text goes, what would stop it, stored keys, second engine, glossary size |
| `pleed refine test` | runs the built-in sample through the saved provider and shows each change |
| `pleed refine key --for <service>` | stores an API key for one service (`openai`, `openrouter`, `ollama`, `lmstudio` or an address); `--delete` removes it |
| `pleed refine set --base-url <url>` / `--command "<cmd>"` | another OpenAI-compatible address / your own program (`--clear-base-url`, `--clear-command` forget them) |
| `pleed refine set --claude-path <path>` / `--codex-path <path>` | where `claude` / `codex` is, when pleed does not find it |
| `pleed glossary import <file>` / `export [<file>]` | the glossary from or to a `term: variant, variant` list |

Every setting, with its default: [settings.md](settings.md#refine).
