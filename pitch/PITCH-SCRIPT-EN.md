# AgentMyco pitch video — on-camera script (EN)

**Championship rule:** the final pitch must be ≤ 6 minutes **including the demo**;
the speaker's face must be visible throughout the pitch.

**How it works:** the screen part is already assembled — `pitch-screen-en.mp4`
(5:39). Deck slides advance on the timeline, and slide 4 (1:10–3:02) has the demo
built in (`video-demo-en.mp4`, 1:52). You record yourself on camera in OBS on top
of this video and read the script below at the pace of the timecodes — so the
picture and speech line up.

**Pace:** ~130–140 words per minute, calm, pausing after numbers. If you fall
behind or run ahead, follow the slide change: the script is anchored to it.

---

## Script by timecode

### 0:00–0:20 · Slide 1 — title

> Hello. I'm Borys Kravchenko, and this is AgentMyco — the operating system for
> your AI agent fleet. It coordinates incident response across agents and records
> how each decision was made. In five minutes I'll show you a working product and
> its economics.

### 0:20–0:50 · Slide 2 — agents are isolated

> The problem is not that companies have too few agents. It's that agents are
> isolated: each has its own memory, its own data, its own vendor. Support sees
> the problem, Analytics doesn't know about it, logistics is unaware. People
> connect them manually — chats, emails, meetings. One incident takes about two
> hours of coordination alone, and losses reach ten thousand dollars. This is the
> TechStore training scenario: forty-seven delivery complaints in one hour.

### 0:50–1:10 · Slide 3 — the fleet grows, connectivity doesn't

> And the agent fleet keeps growing: every vendor brings its own — support,
> analytics, logistics, DevOps. Companies get a toolbox, not a system. Without
> shared memory, one agent's experience never becomes the company's experience;
> and without RBAC and audit, agents can't be trusted with critical processes.

### 1:10–3:02 · Slide 4 — built-in demo (1:52)

The demo has no voice, only captions. Narrate by sub-timecodes:

**1:10–1:15 · demo title**
> Let's watch the demo.

**1:15–1:30 · Incident dashboard**
> This is the TechStore incident in the dashboard: forty-seven affected orders,
> the window from ten o'clock to ten twenty-five. Twenty-five minutes versus two
> hours of manual coordination.

**1:30–1:45 · Context page (semantic search)**
> Shared context: any agent finds findings by meaning. recall@3 is zero point
> eight three.

**1:45–2:45 · terminal, live run**
> Here's a live run. Support publishes a critical incident. Analytics and Ops
> search for evidence by meaning and return findings to the network. Then comes
> the only step that uses an LLM — the plan: severity critical, logistics and
> communication required. The router assembles the executors itself: Ops, Support
> and Analytics, score zero point eight eight. Ops reallocates flow through a
> tool: the MSK-4 hub load drops from one hundred eighteen to seventy point eight
> percent. A second agent, Analytics, independently verifies the result. The task
> is closed, the resolution is in shared context.

**2:45–2:57 · Audit page**
> Every step goes to the journal. A hash chain makes tampering detectable: GET
> audit verify recomputes the chain.

**2:57–3:02 · demo closing card**
> The loop is closed.

### 3:02–3:20 · Slide 5 — four pillars

> Four pillars of AgentMyco. Shared Context — shared memory, where derived
> records inherit access control. Task Router picks the executor by capabilities,
> not by name. RBAC: thirteen permissions and hashed API keys. And an audit
> trail where every step is recorded and a hash chain makes tampering detectable.

### 3:20–3:36 · Slide 6 — one loop

> One loop. An agent publishes an event to shared context; others find it through
> semantic search. The router assembles a team by capabilities. The executor acts
> through a tool; a second agent verifies the result. If there is no tool, it's a
> recommendation — not "completed".

### 3:36–4:00 · Slide 7 — coordination economics A–E

> Coordination economics — five modes of one incident. Manual: two hours and up
> to ten thousand dollars in losses, experience is not retained. Single agent: no
> coordination, but no specialization either. Multiple agents via API: no RBAC,
> audit or routing. AgentMyco: twenty-five minutes and about ten thousand dollars
> in savings. And the repeat case: the network already knows the
> resolution, so the next incident is faster. The numbers are an estimate for the
> training scenario.

### 4:00–4:14 · Slide 8 — the network accumulates experience

> This is the core effect of the network: the first incident leaves its resolution
> in shared context; the second starts with that knowledge already in place.
> Memory belongs to the company, not to the agent vendor. The agent is gone — the
> knowledge stays.

### 4:14–4:32 · Slide 9 — LLM failure

> An LLM failure doesn't break the loop and doesn't widen authority. A mock
> fallback builds the plan, and the substitution is visible: degraded equals true.
> The model only diagnoses; traffic changes require operator confirmation. The
> journal is append-only, and GET audit verify detects tampering. Everything is
> local: data never leaves the perimeter. Two hundred fifty-six tests, three
> skipped — the model ones.

### 4:32–4:48 · Slide 10 — numbers

> The numbers are reproducible. Twenty-five minutes of response versus two hours
> of coordination are different metrics. recall@3 is zero point eight three on a
> sample of twelve documents and twelve queries. Load test: search p50 is one
> hundred seventy-two milliseconds, zero errors. At two thousand records ChromaDB
> responds in four hundred fifty-nine milliseconds.

### 4:48–5:05 · Slide 11 — competitors

> Competitors. Qdrant, Redis Agent Memory and Zep are agent memory, not fleet
> coordination. watsonx Orchestrate is orchestration, but not agent-native.
> PagerDuty is incident management for humans. AWS AgentCore is a cloud
> environment with vendor lock-in. Our niche is coordination of a heterogeneous
> fleet with audit and access inheritance.

### 5:05–5:19 · Slide 12 — who we sell to

> Who we sell to: the first segment is UAE integrators — they deploy agents for
> clients and need a coordination layer. The model is platform plus implementation
> and support. The entry point is one incident, then the whole fleet. Banking,
> retail, public sector — local-first.

### 5:19–5:39 · Slide 13 — what already works and the next step

> What already works: API, dashboard, Docker, three demo scenarios, two hundred
> fifty-six tests. Open code — the project can be verified by running the
> repository. I'm looking for a pilot with one or two companies: one process, one
> incident. Contact: bk dot kravchenko at yandex dot ru. Thank you.

---

## How to record in OBS Studio

1. **Scene:** create a scene "Pitch".
2. **Screen part:** `Sources → + → Media Source` → file `pitch/pitch-screen-en.mp4`.
   In properties: **Loop — off**, **Restart playback when source becomes active —
   off** (otherwise the video starts not at 0:00). Stretch to 1920×1080.
3. **Camera:** `Sources → + → Video Capture Device` → your camera. Place it on
   top of the screen: e.g. a PiP in the bottom-right corner (400×225 or a circle)
   — the face stays visible for the whole pitch and doesn't cover slide text.
   Make sure the camera doesn't cover the title or numbers.
4. **Audio:** `Sources → + → Audio Input Capture` → microphone. Check the level
   in the mixer: peaks around −12…−6 dB, no clipping.
5. **OBS settings:** video 1920×1080, 30 fps; output — MP4 (H.264), quality
   CQP 18–20 or "High". Record to `pitch/pitch-en.mp4`.
6. **Recording:** start recording, then start the media source (right-click →
   "Play", or "Restart"; easier: start recording 2–3 seconds before the video,
   then press "Play"). Read the script by timecodes. After the video ends (5:39),
   wait a second and stop recording.
7. **Check the result:** duration ≤ 6:00, audio and picture in sync, face visible,
   slides not covered.

## Pre-recording checklist

- [ ] `pitch/pitch-screen-en.mp4` opens, duration 5:39
- [ ] Camera and microphone visible/audible in OBS, Windows notifications off
- [ ] Light on the face, neutral background
- [ ] Script printed or open on a second screen (not covering the camera)
- [ ] Timed rehearsal: you fit the timecode windows
- [ ] Final file — `pitch/pitch-en.mp4`, ≤ 6:00, face visible
