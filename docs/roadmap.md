# Seer roadmap

Our goal is to give a new build its first user. Show Seer a problem once, turn the observation into a repeatable check, then let it explore nearby ways the same experience could break. The most valuable output is a short reproducer with evidence from both builds.

This is a direction for 2027, starting from [v0.9.0](https://github.com/w00ing/seer-skill/releases/tag/v0.9.0). Milestones and targets below are proposals. The [Live guide](live.md) describes the implemented interface and its limits.

## The problem we want to solve

Imagine switching workspaces from A to B. The header changes first. The previous workspace's list briefly appears under B, then the correct list loads. A user says “Did you see that?” We want to answer three questions.

1. What was visible at the first bad moment?
2. What is the shortest sequence that reproduces it?
3. Does a fresh run on the proposed fix satisfy the same rule?

In a synthetic v0.9 experiment we changed the header at 400 ms and the list at 620 ms. One run showed a loading placeholder in between, the other showed the old list. Using a simulated clock and capture input with the [stability evaluator](https://github.com/w00ing/seer-skill/blob/v0.9.0/skills/seer/scripts/stable_wait.py) and real CLI verification, both runs reached one second of stability at 1.75 s and produced byte-identical final PNGs. The sample at 500 ms distinguished them. An ideal 250 ms sampler would miss the entire 220 ms interval at 30 of 250 possible start offsets spaced 1 ms apart. This calculation does not measure hardware capture performance.

[OpenAI's Skydive](https://openai.com/index/meet-skydive/) demonstrates the value of observing while an action is still in progress. [Playwright's trace viewer](https://playwright.dev/docs/trace-viewer) makes individual actions inspectable. We want native macOS workflows to have both properties, plus a way to test the same expectation on the next build. Seer can start with a human or an existing test driver operating the app. It does not require access to another agent's private stream.

## Milestones

| Stage | What a developer should be able to do | Evidence to collect before expanding |
|---|---|---|
| **Live · v0.10** | Observe one exact window for a bounded interval. Locate a transient violation even when the final screen looks correct. | Measure detection by duration, false alarms and missing observations on a controlled AppKit fixture. |
| **Learn · developer preview** | Mark the last few seconds with a shortcut. Contrast a good example with a bad one. Review a proposed rule and decide what to keep. | At least three of five external developers create a check in five minutes without assistance and reuse it on their next build. |
| **Repeat · v1.0 candidate** | Replay a user flow on two builds with the same initial state and test data. Hand a coding agent a local report aligned at the first divergence. | Reproduce and recheck three core flows in each of two desktop apps. Count failures to reproduce separately from tool errors. |
| **Explore · months 4–6** | Vary timing, cancellation, response order, window size or language around a known flow. Remove unnecessary steps from a failing path. | Find additional confirmed regressions over fixed tests on an equal time budget. Track duplicate and rejected findings. |
| **Product-aware QA · months 7–12** | Use a code change and previously approved expectations to choose high-risk flows. Compare old and new builds and recheck a fix. | Check whether independent projects return for their next release and how many newly discovered issues reach a verified fix. |

## Live evaluation

- Run a synthetic app with known transitions. Keep the expected schedule outside the observer. Pin the rules before measuring. Use [single-window capture](https://developer.apple.com/documentation/screencapturekit/sccontentfilter/init%28desktopindependentwindow%3A%29) and [frame status and timing](https://developer.apple.com/documentation/screencapturekit/capturing-screen-content-in-macos).
- Start with 150 trials. Vary onset and run 30 clean transitions, 30 each with intended 100, 220 and 400 ms violations, and 30 incomplete observations. Target at least 57/60 detections in the two longer groups, at most one clean false alarm and zero passes for incomplete observations. Report 100 ms separately. Distinguish scheduled duration, actual fixture updates and observed samples.
- Treat Accessibility notifications as optional cues on [elements that support them](https://developer.apple.com/documentation/applicationservices/1462089-axobserveraddnotification). Keep their timestamps separate from pixels. OCR can label evidence but cannot prove absence.
- Pilot a workspace switch and a capture/export flow with isolated test data. A completion label alone cannot prove a file was written. Use a separate check in an authorized output directory. If only the fixture works, improve observability or add optional app signals before expanding exploration.

## Design commitments

- Select one test window, make observation and cancellation explicit, and stop on loss of identity. Keep only bounded in-memory context by default. Leave audio off. Review raw images, text and paths before sharing anything.
- Separate observed facts, inferred causes and unknowns. A later recovery cannot erase a confirmed violation. Missing evidence cannot authorize a pass. Keep rules and approved baselines independent of code changes, with explicit review for updates.
- Store the setup, actions and expected outcomes separately. Re-evaluating a recording can debug a rule. Verifying a fix requires a fresh run. Explore state-changing flows only in resettable test environments.
- Keep the observation engine, evidence format, offline checks and intentionally broken fixture open to contributors. Use CLI and MCP as entry points. Keep hosted CI checks reproducible without desktop permissions and measure real windows separately.

The primary outcome is a new regression that a person confirms and a fresh run verifies as fixed. Track run time, attempts, false alarms and inconclusive runs alongside that count.
