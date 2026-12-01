# Cleanup

Things to remove later, one per line: the path, why, the date. Removals happen in a batch after confirmation.
- /var/tmp/wcat-dapi/ (Hermes clone and its signed-in home, store venvs, builds, runs): rules-trial work folder; keep until the results are in cli-testing. 2026-11-27
- /var/tmp/wcat-dapi/hermes-home/auth.json: the owner's Codex sign-in for the benchmark; remove (or sign out) once the rules-trial round ends. 2026-11-27
- /var/tmp/wcat-dapi/superseded-corpus-187b3c8e/: retrievals and the Mem0 build of the corpus without date lines, kept as evidence of the amendment. 2026-11-27
- /var/tmp/wcat-dapi/probe-artifacts/: files the first Hermes probe left in its home. 2026-11-27
- Docker container wcat-dapi-hindsight-slim and image ghcr.io/vectorize-io/hindsight:1.0.0-slim (1.4 GB): Hindsight slim variant. 2026-11-27
- /var/tmp/wcat-dapi/node and /var/tmp/wcat-dapi/memo-cli: node and memo copies the jailed agent runs in experiment 2 and the unrestricted rows. 2026-11-27
- /var/tmp/wcat-dapi/memo-template: memo state with e5-small downloaded once, copied per session. 2026-11-27
- /var/tmp/wcat-dapi/agent-tools/: search tool scripts bound into the jail. 2026-11-27
- /var/tmp/wcat-dapi/wcatbench-home/builds-dev and builds-e3: dev set and e3 gate store builds. 2026-11-27
- /var/tmp/wcat-dapi/superseded-memo-titles, superseded-ov-levels, superseded-e3-hindsight-race: pre-fix evidence, reported apart. 2026-11-27
- /var/tmp/wcat-dapi/agentmemory: AgentMemory npm install and its throwaway home. 2026-11-27
- /var/tmp/wcat-dapi/wcatbench-home/runs/e1-prefix: symlinks to the pre-fix memo and OpenViking evidence, for their summary rows. 2026-11-27
- /var/tmp/wcat-dapi/superseded-e2-ov-loop: experiment 2 OpenViking chains that failed on the SDK event-loop bug, kept as evidence. 2026-11-27
- /var/tmp/wcat-dapi/hermes-stray-e2-kill: Hermes home files left by a session I stopped mid-run (contains no sign-in). 2026-11-27
- /home/leemour/.cache/wcat-bench2/stores/fixture: wcat store and HOME templates built from the tiny test fixture for the round 2 canary (279 MB, mostly the embedding model). 2026-11-30
- /home/leemour/.cache/wcat-bench2/runs/fixture: round 2 canary, skill-probe and judge calibration runs on the tiny fixture. 2026-11-30
- /var/tmp/wcatjudge: empty working folders the round 2 judges run in, one per judge call. 2026-11-30
- /home/leemour/.cache/wcat-bench2/stores/1x/wcat.failed-dialog-kind: partial 1x wcat build that stopped on the dialog chat kind; replaced by a fresh build. 2026-11-30
- /home/leemour/.cache/wcat-bench2/runs/1x/aside-2026-11-30-whole-key-sheets: 1x calibration and stage 1-2 judge outputs made with empty `required` (whole-key sheets), kept until the rejudge is reviewed. 2026-11-30
- /home/leemour/.cache/wcat-bench2/stores/1x/aside-2026-11-30-owner-author: 1x wcat store and wcat-a/wcat-b HOME templates built with the owner as author of payment and call notes; replaced by a rebuild. 2026-11-30
- /home/leemour/.cache/wcat-bench2/runs/1x/aside-2026-11-30-owner-author: 1x canary output on the store above, and the wcat-a/wcat-b k01 sessions that ran on it. 2026-11-30
- /home/leemour/.cache/wcat-bench2/runs/1x/aside-2026-11-30-calendar-organizer: gate-key k13 session and its stage-3 verdicts from before the organizer line in gate-key context. 2026-11-30
- /home/leemour/.cache/wcat-bench2/runs/1x/aside-2026-11-30-key-fixes: stage-3 verdicts on k09, k24, k28, gate-key k28 session and calibration from before the key fixes and the document-writer rule. 2026-11-30
- /home/leemour/.cache/wcat-bench2/runs/net-check: two real sessions (gate-none, gate-key on k14) that checked the closed network reaches the model. 2026-12-01
- /home/leemour/.cache/wcat-bench2/runs/1x/aside-2026-12-01-open-network: canary outputs from before the closed network, and one with the probe-marker bug. 2026-12-01
- /home/leemour/.cache/wcat-bench2/runs/1x/aside-2026-12-01-k28-today: the five k28 sessions and verdicts asked with «сегодня», before the reworded question. 2026-12-01
- /home/leemour/.cache/wcat-bench2/data/1x-before-2026-12-01-key-fix: 1x key bank and questions before the key-picker fix of 2026-12-01 (burst evidence, near-name check, k08/k09/k28 reworded). 2026-12-01
