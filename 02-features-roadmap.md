# Features to build on top of the base model

This document assumes the base model from `01-base-build-prompt.md` is working: Telegram photo ingestion, validated operations, a confirm step, a SQLite database with a full event log, a morning digest, and a weekly report. Every feature below is designed to extend that foundation without breaking its central rule: **task state lives in the database, and the LLM only proposes changes that code validates and the user confirms.**

Each feature lists what it is for, how to build it against the base model, what it touches in the schema, and what to watch for. Anything marked *verify* is something I could not confirm and should be tested on the target platform before committing to the design. Effort is a rough relative guide (S, M, L), not a time estimate.

## How features plug in

Features should arrive as small modules that use three extension points the base model already provides. The first is the `EventSink` dispatcher in `core/events.py`, which fires after every committed task change and is how sync features learn about changes. The second is the `VisionExtractor` protocol, which is how alternative model providers are added. The third is the nullable placeholder columns on `tasks` (`project`, `estimate_minutes`, `recurrence_rule`, `waiting_on`, `waiting_until`, `external_refs`) which exist so these features need no history-losing migration. A feature that cannot be built through these points should prompt a design discussion before it changes core code. Where a feature needs new tables, add a numbered migration, and keep the feature switchable by configuration so people who don't want it never see it.

## Tier 1: small changes with high value

### Project tagging (S)

Give every task a project or client label, populated from the `project` column. Maintain a user-editable `projects.toml` listing each project's canonical name and aliases, inject it into the extraction context, and have the model emit `project` on `create_task` operations when a line clearly refers to one. Code, not the model, maps aliases to canonical names and rejects unknown values by flagging them. This unlocks per-project views (`/project <name>`), per-project sections in the weekly report, and the retrospective analytics below. Add the field early because history that was never tagged cannot be tagged retroactively. Watch for aliases that collide, and for tasks that span two projects; allow only one label to start with.

### Chronic-reschedule intervention (S)

The reschedule count is the project's most distinctive metric, so use it. When a task reaches a configurable `reschedule_count` (default 3), the morning digest stops carrying it quietly and presents it separately with a forced choice through inline buttons: split, set a hard date, drop, or keep. "Split" should open a short Telegram flow that asks for the sub-tasks, creates them, and drops the parent through ordinary events. Chronically rescheduled tasks are usually too vague or too large, so the value is in making you decide. Watch for notification fatigue: cap the number of such prompts per day.

### Personal glossary and correction loop (S)

Log every correction made during the confirm step, meaning each time the user edits a title or fixes a misread, together with the original transcription. A `glossary.txt` file holds domain terms, names and abbreviations, and is appended to the extraction prompt. A small command can promote frequent corrections into the glossary after you approve them. This improves accuracy on hosted and local models alike and costs almost nothing. It needs an edit-before-confirm step in the Telegram flow, which the base model may only support as confirm or cancel, so build that interaction first. Keep the glossary short, since a long one wastes tokens and can bias the model.

### Waiting-on tasks (S)

Use `waiting_on` and `waiting_until`. A task marked as waiting for a person or an external event leaves the active list and reappears on its follow-up date with a nudge, and a task still waiting after a configurable number of days raises a reminder. Teach the extraction prompt a convention for it, for example a line ending in `(waiting: supplier, 3d)`, and parse it in code where possible. This covers the most common way follow-up tasks quietly die.

### Recurring tasks (M)

Store an RFC 5545-style rule in `recurrence_rule` and generate instances in the scheduler rather than relying on the user to rewrite them nightly. Decide the semantics before coding and write them down: whether the next instance is created when the previous one is completed or on a fixed calendar schedule, and whether a missed instance counts as a reschedule (it should not). Use a vetted recurrence library instead of writing rule logic by hand. Test across month ends, leap days and time-zone boundaries.

### Daily log file (S)

At the end of the day, after the confirm step, write a Markdown summary of what was accomplished, what remains open and what moved, with reschedule counts. It is generated entirely from SQL, with no LLM call. Write it to a configurable directory, which can be a synced folder such as an iCloud Drive or Obsidian vault folder. One file per ISO date, regenerated rather than appended if the day's data changes later, so a late completion never leaves a stale file. This is the simplest and most portable form of the "daily note" idea, needing no automation permissions on any operating system. The trigger should be the confirmation event, not a fixed clock time, because before confirmation the database does not yet reflect the day's page.

## Tier 2: medium effort

### Quick capture (M)

Treat any plain text message or forwarded message sent to the bot during the day as an inbox item that is not yet a task. At the evening confirm step, fold the inbox into the same proposal as the photographed page so the user reviews everything at once. This avoids holding things in memory until the end of the day. Keep inbox items separate from tasks until confirmed, so a stray message never changes the plan.

### Conversational queries and commands (M)

Let the user type free text such as "what's overdue on project X?" or "push everything from today to Wednesday". Implement it as a tool-using call where the model is given read-only query functions and *proposal-producing* write functions, never direct writes. A write request produces a diff that goes through the same confirm step as a photograph. This gives the agentic feel without giving the model authority over state. Log all calls and enforce the per-day call limit. Be careful with ambiguous bulk operations, and cap how many tasks one request can affect without an extra confirmation.

### Estimates and capacity warnings (M)

Use `estimate_minutes`. Allow estimates in notes (`~2h`) and in commands. When the day's total estimate exceeds a configurable capacity, the digest warns and suggests what to move. Once completion timestamps accumulate, compare estimated and actual durations per task type or project. Actual duration needs a start signal, which the base model does not capture, so either add a "started" button or measure only creation-to-completion and label the figure honestly as elapsed time, not effort.

### Calendar awareness (M)

Read calendar events and show them alongside the day's tasks, and warn when a task-heavy day is already full of meetings. The calendar is read-only here, and tasks are never written into it. Prefer a standards-based source such as an iCalendar feed or CalDAV over a platform-specific API, so the feature works for everyone, and add an optional platform-specific reader for macOS if there is demand.

### Attachments (M)

Let the user send a photo, PDF or file to the bot with a caption such as `#12` to attach it to a task. Store files in a configurable directory with a database record linking file, task and timestamp, and show attachment counts in task views. Decide a retention policy and document it, since this feature stores the user's private files. Strip image metadata, as with note photos.

### Voice notes (M)

Telegram sends voice messages as audio files. Transcribe them locally with a speech-to-text engine (a `whisper.cpp`-class engine is the usual choice, with a hosted option as an alternative), then feed the transcript into the same pipeline as a typed message, so it becomes inbox items and operations. Speed on low-power devices such as a Raspberry Pi is something I have not verified, so benchmark before promising it, and make the model size configurable. Keep transcripts out of logs above DEBUG for the same privacy reasons as images.

## Tier 3: platform integrations

### Apple Reminders sync (L)

Push the day's dated tasks into a dedicated Reminders list so they appear in the Today view and the widget and fire native alarms on every Apple device. Reminders has no public REST API, so this needs a small component running on a Mac that uses EventKit, either a bundled helper written in Swift or an existing command-line tool (check that it is maintained before depending on it). The Mac component should fetch tasks from the server over a private network such as Tailscale and run under `launchd` on a short interval so it catches up after sleep. Give each reminder a due time, not only a date, so it lands in Today and alerts.

The hard part is two-way sync. If it is push-only, completing a task in the widget never reaches the database and the history is wrong. The helper must also read back changes: a completion becomes a `complete` event, a changed due date becomes a `reschedule` event with the count incremented, and a deleted reminder is flagged for the user rather than treated as completion. Store the EventKit identifier in `external_refs`. Decide the conflict rule explicitly: the database wins on titles, Reminders wins on completion and due dates. Verify that EventKit identifiers survive iCloud resyncs and that the macOS version in use grants the required permission level. Test that the widget shows items from a custom list. Only dated, actionable tasks belong in Reminders; notes and objectives stay in the database.

### Apple Notes daily summary (M)

An alternative to the daily log file for people who want the summary inside the Notes app. Notes has no public API, so the Mac helper drives it with AppleScript/JXA or a Shortcuts shortcut run from the command line. Automation permissions are granted to the process that runs the script, so test from the scheduled context and not only from a terminal. Store the note identifier per date so reruns update one note rather than creating duplicates. Scripted notes may not be able to create native checklist items, so plan for plain bullets, and verify on the target macOS version. Prefer the Markdown daily log unless the Notes app specifically matters.

### Other task and calendar apps (M each)

Export to or sync with Todoist, Google Tasks, Microsoft To Do, Obsidian or Google Calendar, each as an `EventSink` plus an optional read-back poller. Each needs its own mapping of statuses and dates, and its own answer to the two-way problem described for Reminders. Check each service's API limits and authentication model before committing, and keep the database authoritative. Prioritise by what people ask for, and ship them as optional extras, not core dependencies.

### Inbound webhooks and monitoring alerts (M)

Accept signed HTTP webhooks that create tasks from external systems, for example a monitoring tool raising a fault. This needs a small HTTP server, which is a new attack surface, so require HMAC signature verification, bind to a private interface by default, and rate limit. Key each created task on the external alarm ID so a persistent fault does not create a new task every polling cycle, and either auto-close the task when the alarm clears or flag it for the user. Never put secrets in the webhook payload or logs.

## Tier 4: providers and interfaces

### Additional model providers (S to M each)

The base model already ships an OpenAI-compatible provider (the free-model path) and an Anthropic provider (the upgrade path), both behind the `ChatModel` interface and the shared provider contract test suite. Further providers, such as other hosted APIs with their own formats, are added by writing one file in `adapters/llm/` that passes that suite, plus a preset entry and a section in `docs/providers.md`. Verify the Anthropic provider against the live API as soon as a key is available, since the base model can only test it with mocked responses. Keep documenting the trade-offs honestly: small local models are generally much weaker than hosted frontier models at messy handwriting, at matching carry-overs to existing task IDs, and at reliable structured output, and free hosted tiers may use submitted data for product improvement.

### Model routing and cost tiers (M)

Once more than one provider is configured, route by task instead of using one model for everything. Examples: a free or cheap model for the first pass, with escalation to a stronger model only for pages where the guards flag many operations; a cheaper model for report narratives; a local model for the transcription stage and a hosted one for interpretation. Record per-call cost estimates from the `llm_calls` table, and show monthly totals in `/status`. Keep routing rules declarative in configuration, and keep the guards and confirm step unchanged, since correctness must not depend on which model handled a page. Measure with the `eval --compare` harness before adopting any routing rule.

### Fully local, low-resource pipeline (L)

The base model's two-stage mode already allows a local transcriber with a text interpreter. This feature goes one step further for users who want zero API cost and full privacy: combine a small on-device OCR or document model with strict note conventions so that code, not a model, does the interpretation. The user writes checkboxes (`[ ]`, `[x]`), line prefixes (`T:`, `N:`) and explicit dates, a deterministic parser turns the OCR text into operations, and fuzzy matching (for example `rapidfuzz` above a configurable threshold, with a grey zone sent to the user for confirmation) handles carry-overs. This trades writing freedom for privacy and cost. Implement it as another `VisionExtractor`. Benchmark candidate OCR models on real handwriting from several users before recommending any, and state the memory and speed requirements per device only after measuring them.

### Additional chat interfaces (M each)

Add Matrix, Discord, Signal, WhatsApp or email as alternative front-ends. This requires first extracting the Telegram adapter's behaviours (allowlist, album handling, diff rendering, buttons, confirm flow) into an interface-neutral layer, which is a refactor worth doing once a second interface is actually planned. Some platforms impose approval processes or templates for proactive messages, which affects the morning digest, so check each platform's rules before choosing.

### Web dashboard (L)

A read-mostly local web UI: open tasks, history, reschedule heatmap, reports, and an evaluation viewer. Serve it only on a private interface with authentication, since it exposes the whole task history. Build it on the same core functions as the bot and keep it optional.

## Tier 5: analytics and reporting

### Weekly report as a deliverable (M)

Extend the base report into a polished export (Markdown, HTML or PDF) with per-project sections and a short LLM-written narrative placed above numbers that code has already computed. The narrative must not change or restate figures differently, and the numbers section is always rendered by code. For anything sent to a manager or a client, add an explicit redaction option, because task titles can contain names and commercial details.

### Retrospective analysis (M)

Compute completion rate by weekday, project and task type, the distribution of reschedule counts, the average time from creation to completion, and which kinds of task slip most. This only works if project and type fields were populated from the start of the data, so it depends on the project-tagging feature. Present it in the weekly review and optionally in the dashboard. Keep claims modest: with a few weeks of data from one person, these are observations, not statistics.

## Tier 6: project health

### Multi-user support (L)

The base model is single-user by design. Supporting several people means a `users` table, per-user data scoping on every query, per-user timezone, digest time and conventions, per-user API budgets, and an admin flow for the allowlist. Do this as a deliberate rewrite of the data layer, not as a patch, and test data isolation explicitly, since a scoping bug leaks one person's notes to another.

### Internationalisation (S to M)

Externalise bot messages for translation, support non-English handwriting through prompt conventions, and handle locale-specific date formats in `/move` and in extraction. Test right-to-left scripts and mixed-script pages with real samples.

### Plugin mechanism (M)

Once three or four integrations exist, formalise them as plugins discovered through Python entry points, each declaring its configuration schema and the events it consumes. Resist doing this early: an abstraction built before the second and third real use cases is usually wrong.

## Suggested order

Build in this sequence, and run the base model for a few weeks between the first and second steps so real usage shapes the priorities. First: project tagging, the chronic-reschedule intervention, and the glossary and correction loop, because they use what makes this different from an ordinary to-do app, namely that it knows your history. Second: the daily log file, waiting-on tasks and recurring tasks. Third: quick capture and conversational commands. Fourth: platform integrations, starting with whichever one the contributors actually use. Provider and interface work can proceed in parallel at any point because it sits behind existing protocols.

## Risks across all features

Scope creep is the main one. Every feature adds prompts, confirmation steps and failure modes, and the system is only useful while the user trusts the confirm step enough to keep using it. Each addition should be switchable off, documented in `docs/semantics.md` if it changes what a number means, and covered by offline tests. Any feature that sends new categories of data to a third party, such as calendar contents, attachments or voice, must update `docs/privacy.md` in the same change.
