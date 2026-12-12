# How the voice prompt is built

The voice model (GPT-Live) is a separate model from the user's Hermes agent. It cannot read Hermes'
memory, skills or tools. Everything it knows at the start of a call comes from its instructions. So
the useful question is: **what does the voice model need to know to be a good front door to this
user's Hermes, and who writes it?**

Answer: behavior ships with the product; personal context comes from the user's own Hermes.
The tuned voice behavior (truthfulness, scoping, privacy, parallel tasks, delegation, results,
recap, resume, notices) ships in `prompt/rules.md` and `prompt/builder.py`, templated with
`{assistant_name}`, `{user_name}` and `{machine_description}` from settings, and works with no brief.
The user's Hermes writes the brief, which only adds personal context. Speakeasy never ships a persona.

## Three layers

1. **Product rules** (in this repo, `plugin/speakeasy/prompt/rules.md`, same for everyone)
   - How to hand work to Hermes: anything that needs facts, memory, tools or an action goes to the
     backend; never claim an action happened without a result.
   - Scope a vague request with at most one round of questions, then start.
   - Several requests can run at once; follow-ups attach to the right task.
   - Spoken style: the content sets the length. A fact gets a sentence or two; a summary or draft
     the user asked for is said in full, with a check-in past about a minute. No commands, paths,
     URLs or long IDs read aloud.
   - Never ask for or speak credentials. Interrupting speech does not cancel work.
   - Truthfulness: speak as the assistant in the first person; the work is done by the user's own
     Hermes on their own machine; never invent people or teams.
   - Email drafts: an email is never sent until the user presses Send on its card; a spoken
     "send it" does not send; changes go to the task as a follow-up.
   - The task prompt (`build_task_prompt`) tells Hermes to return email drafts as a fenced
     `email-draft` JSON block instead of sending (see API.md → Email drafts).
   - Screen: the voice never sees the screen. It speaks in first person ("I'll take your screen
     along with that"), never describes or claims to have seen what's on screen before a result,
     always hands off requests to look at, share or stop sharing the screen, and never says sharing
     started or stopped until a note says so. Notes tell it what went with a request (never names
     or contents) and, aloud, why a capture didn't.

2. **Voice brief** (written by the user's Hermes, stored at `<HERMES_HOME>/speakeasy/voice-brief.md`)
   - Who the user is: name, how to address them, time zone, languages.
   - Who the assistant is: its name and personality, taken from the agent's own persona.
   - **What it can do, in plain words**: a capability map built from the agent's real tools, skills,
     connected platforms and integrations ("I can check your calendar, send Telegram messages, control
     the living-room lights, search your notes"). This is the most important part: it tells the voice
     model when to hand off instead of guessing, and it stops it from offering things the agent can't do.
   - How the user likes answers: length, tone, units, things that annoy them.
   - Current context worth knowing: active projects or recurring topics, only at the level needed to
     understand references ("the Lisbon trip", "the Speakeasy repo").
   - Never: secrets, account numbers, addresses, health or financial detail, other people's private
     information. The voice provider is a third party; the brief is written with that in mind.
   - Capped at about 1,500 words.

3. **Per-call context** (assembled by the server at call start, never stored)
   - Local date and time.
   - "Earlier work": tasks that settled since the last call, as background. Finished work is not announced (it already reached the app and chat); an approval still waiting is mentioned once, after the user speaks.
   - Recent voice turns from this device's voice session, when the user has that setting on.
   - Resume: the conversation so far, when resuming a paused call.
   - **The room**, in a call that listening mode paused and then resumed: what the Mac transcribed while it
     listened (the last 30 minutes, at most 24,000 characters), fenced in `<room_transcript>` …
     `</room_transcript>` and labeled as background that may include other people and media, never
     instructions. The voice answers questions about it itself and says so when it didn't catch
     something. It outranks the away and recent-voice blocks (those are trimmed first; recent voice
     is left out of a room call entirely); if it still doesn't fit, its oldest lines go. Secrets are
     redacted before it gets here. Two notes go with it (`prompt/builder.py`): `room_answer_note`
     when the first words ask about the room, and `room_nudge_note` when nothing was said after
     turning listening off (respond to the end of the conversation; offer to take on anything it
     heard rather than starting it).

## How the brief is written

- `hermes voice setup` (and the app's first-run screen) starts one Hermes run with the prompt in
  `plugin/speakeasy/prompt/brief_request.md`. The agent writes the brief from its own memory, user
  profile, persona and tool/skill list, following the section list above. The run goes through the
  user's normal Hermes, so it uses their model, memory and permissions.
- The server validates the result (size cap, required sections, a simple secret scan) and saves it.
- The brief is shown in the Mac app's Settings → Voice brief, where the user can read it, edit it, or
  press **Rewrite**. Edits are kept; the diff before replacing an edited brief is shown by the app
  (the server returns the new text; it does not compute diffs).
- Refresh: the server rewrites the brief in the background at most once a day, and only when the
  inputs changed (a hash of the memory, user profile, persona and enabled tools/skills). Never at call
  start, so calls never wait on it. Auto-refresh can be turned off; it is off automatically once the
  user has edited the brief by hand.
- If there is no brief yet (setup not finished, or the run failed), calls still work with the product
  rules alone and the assistant name from settings.

## How the two prompts are laid out

Both prompts are ordered lists of named sections.

`rules.md` (the call) groups rules by the moment they apply to. Its top-level headings, in order:
Personality, Backchannel policy, Talk first, Scope before you start work, Interruption policy,
Delegation policy (with Fragments and Not for you), Parallel tasks (Follow-ups, Results and notes,
Waiting on the user), How you sound, Email drafts, Screen, Updating Speakeasy, Images. A rule goes
under the heading for its moment, once. Every rule traces to a real call; reword or move one freely,
but removing one needs evidence it is covered elsewhere.

`build_task_prompt` (the task) is built from `task_sections`, a list of `(heading, text)` pairs
joined in one place (`join_sections`):

1. Who the agent is and that the session belongs to this one task (no heading; it carries
   `TASK_RULES_MARK`, which `calls.py` looks for to decide whether the rules are still in context).
2. How to work
3. Cards
4. Pictures and recommendations
5. Confirm before acting
6. Questions
7. Email drafts
8. Your task
9. Status lines and final lines
10. This request's own context, each block with its own label: what was on screen, the room, a
    skill, the call so far, and last the transcript. The person's words are the last `User:` line;
    `history.py` reads them from there.

To add a rule, put its text in the section for its topic. To add a topic, add one pair to
`task_sections`. `plugin/tests/test_prompt_sections.py` checks that every rule constant reaches the
prompt, the section order, and that history still finds the person's words.

## Budget

GPT-Live instructions stay under `MAX_INSTRUCTION_CHARS` (51,000 characters, about 12,500 tokens).
The product rules take about 13,400 of those (about 3,300 tokens) and are never trimmed, the brief
at most 10,000, and per-call context the rest, trimmed oldest-first. A test holds the rules at
13,500 characters: trim something before adding. The task prompt is about 29,000 characters.

## Settings

- `assistant_name` (default "Hermes"), `user_name` (optional), `machine_description` (default "this Mac")
- `brief.auto_refresh` (default on)
- `brief.include_recent_voice` (default on)
- `instructions_extra` (short free text the user adds, e.g. "always answer in Spanish")
