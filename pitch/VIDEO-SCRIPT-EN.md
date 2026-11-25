# AgentMyco demo video — script (EN)

**Goal:** in 4–5 minutes show the jury a working product, not slides.
**Format:** 1920×1080, 30 fps, MP4 (H.264). Screen recording + voice-over.
**Tone:** calm, confident, no hype. Facts and live demo.

> Note: the demo terminal prints in Russian. For the EN package, either (a) add English
> subtitles + voice-over while keeping the original terminal, or (b) localize the scenario
> output to EN (see PHASE4-PLAN.md, optional task). Recommended for a Dubai-style
> international submission: option (b) if time allows, otherwise (a).

---

## Storyboard

| Time | Shot | What we show | Voice-over |
|---|---|---|---|
| 0:00–0:15 | Title card + Incident dashboard | Slow zoom on the incident timeline | "47 delivery complaints in one hour. The support agent sees the problem. Analytics doesn't. Logistics is unaware. Usually this means two hours of manual coordination. AgentMyco closes such an incident in 25 minutes." |
| 0:15–0:50 | Problem diagram / Agents page | Isolated agents, manual chats | "The problem is not that companies have too few agents. It's that agents are isolated: each has its own memory, its own data, its own vendor. Companies buy tools — and get a set of loners. People spend hours connecting them." |
| 0:50–1:25 | Solution title + Context page | Four pillars, context publishing | "AgentMyco is a shared nervous system for the agent fleet. Shared semantic context, capability-based routing, access control, immutable audit. Any agent publishes a finding — any other agent finds it by meaning." |
| 1:25–2:45 | **Terminal: live run** | `python scripts/scenario_incident.py` | "Here is a live run. Three agents: support, analytics, operations. Support publishes a critical incident. Analytics and Ops search for evidence by meaning and return findings to the network. Then the only step that uses an LLM: the plan. Severity — critical. Required capabilities — logistics and communication. The router assembles the executors: Ops and Support, score 0.88. The task is completed, the resolution goes back to context." |
| 2:45–3:20 | Second run / "second incident" block | Second incident starts with existing knowledge | "The key effect of the network: the second incident starts with the resolution of the first. You can replace the agent — the knowledge stays with the company. That's why this is infrastructure, not another chatbot." |
| 3:20–3:55 | Audit dashboard + LLM degradation terminal | `degraded=True`, audit log | "If Ollama is unavailable, the loop doesn't break: a built-in fallback builds the plan, and the substitution is honestly visible in the audit log. Agent keys are hashed. Everything is local: data never leaves the perimeter. 219 automated tests; acceptance passes with the model switched off." |
| 3:55–4:25 | Dashboard/terminal: numbers | 2h → 25 min, savings, recall@3 | "The numbers: two hours versus 25 minutes. Estimated savings — about $10K per incident. Search quality — recall@3 = 0.83. Everything is reproducible: repository, tests, Docker." |
| 4:25–4:45 | Closing card | Logo, contact, CTA | "AgentMyco. Not another agent — a network for all agents in the company. I am looking for a pilot: one process, one incident, four weeks. Let's turn the agent fleet into a system." |

**Total:** ~4 min 45 s. Pace ~140 wpm, pause after key numbers.

---

## Full voice-over

> 47 delivery complaints in one hour. The support agent sees the problem. Analytics doesn't. Logistics is unaware. Usually this means two hours of manual coordination. AgentMyco closes such an incident in 25 minutes.
>
> The problem is not that companies have too few agents. It's that agents are isolated: each has its own memory, its own data, its own vendor. Companies buy tools — and get a set of loners. People spend hours connecting them: chats, emails, meetings.
>
> AgentMyco is a shared nervous system for the agent fleet. Four pillars: shared semantic context, capability-based task routing, access control, and immutable audit. Any agent publishes a finding. Any other agent finds it by meaning. The platform decides who executes, and records every step.
>
> Here is a live run. Three agents: support, analytics and operations. Support publishes a critical incident to shared context. Analytics and Ops search by meaning — and return findings to the network, not to their own memory. Then the only step that uses an LLM: it builds the plan. Severity — critical. Required capabilities — logistics and communication. The router assembles the executors itself: Ops agent and Support agent, score — 0.88. The task starts, the resolution returns to context. The loop is closed.
>
> And here is the key effect of the network. The second incident starts with the resolution of the first: the network has accumulated experience. You can replace the agent — the knowledge stays with the company. That's why this is infrastructure, not another chatbot.
>
> On reliability. If Ollama is unavailable, the loop doesn't break: the built-in fallback builds the plan, and the substitution is honestly visible in the audit log. Agent keys are stored hashed. Everything is local: data never leaves the perimeter. 219 automated tests, and the acceptance test passes with the model switched off.
>
> The numbers. Response time: two hours versus 25 minutes. Estimated savings — about $10K per incident, $250–350K per year at two or three incidents a month. Search quality: recall@3 — 0.83 on multilingual embeddings. Everything is reproducible: repository, tests, Docker.
>
> AgentMyco. Not another agent — a network for all agents in the company. I am looking for a pilot: one process, one incident, four weeks. Let's turn the agent fleet into a system.

---

## Recording checklist

- [ ] Terminal encoding UTF-8 (`chcp 65001` on Windows)
- [ ] Terminal font 16–18 pt, dark theme, window at 1920×1080
- [ ] Clean desktop, Windows notifications off
- [ ] `python scripts/scenario_incident.py` dry-run done — DB resets, output stable
- [ ] `python scripts/seed.py --reset` done for the dashboard
- [ ] API and Streamlit running: `agentmyco` and `streamlit run src/dashboard/app.py`
- [ ] Microphone checked; voice recorded on a separate track
- [ ] OBS: 1920×1080, 30 fps, CQP 18–20

## Shot order

1. **Terminal.** Record the full `python scripts/scenario_incident.py` run (2–3 min), no cuts. Zoom in on key blocks in post.
2. **Dashboard.** Open `http://localhost:8501`: Incident timeline, Context search, Audit filters.
3. **Tests.** `pytest -q` → green `216 passed, 3 skipped`.
4. **Voice.** Record paragraph by paragraph, 2–3 takes each.
5. **Edit.** Assemble, add English subtitles with numbers, ambient bed at −20 dB, export MP4.

## Editing notes

- Duplicate key numbers as on-screen captions: "2h → 25 min", "recall@3 = 0.83", "219 tests".
- Highlight terminal lines: `severity=critical`, `assigned ... score=0.88`, `closed task ... (completed)`, `plan source=platform`.
- Do not speed up the live run — honest speed is itself an argument.
- Subtitles are mandatory: the jury may watch without sound.

## Acceptance criteria

- [ ] Duration 3:30–5:00
- [ ] Working product visible: terminal + dashboard, not slides only
- [ ] Voice intelligible, music does not mask speech
- [ ] All numbers match the current repository state
- [ ] Title and closing card with contact
- [ ] File plays on a clean machine (VLC/browser), audio present
