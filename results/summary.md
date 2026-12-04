| metric | no healing | rule-based | AI (LLM) | hybrid (rules + LLM) |
|---|---|---|---|---|
| trials | 48 | 48 | 48 | 48 |
| detection rate | 100.0% | 100.0% | 100.0% | 100.0% |
| false alarms (fault-free period) | 0 in 2.0 min | 0 in 2.0 min | 0 in 2.0 min | 0 in 2.0 min |
| MTTD median / mean | 1.25 s / 1.45 s | 1.87 s / 1.8 s | 1.61 s / 1.68 s | 1.92 s / 1.86 s |
| top-1 localisation | 100.0% | 100.0% | 100.0% | 100.0% |
| top-3 localisation | 100.0% | 100.0% | 100.0% | 100.0% |
| recovered within 60 s | 0.0% | 100.0% | 100.0% | 100.0% |
| remediation success (healed by an action) | – | 100.0% | 100.0% | 100.0% |
| first action correct | – | 83.3% | 100.0% | 100.0% |
| actions per incident | 0.0 | 1.17 | 1.0 | 1.0 |
| MTTR median / p90 (recovered) | – / – | 9.43 s / 19.17 s | 18.92 s / 21.61 s | 12.14 s / 19.3 s |
| failed user requests (total) | 9469 of 21406 | 999 of 4162 | 2095 of 7220 | 1251 of 5273 |
| LLM calls / median latency | 0 / – | 0 / – | 48 / 9684.0 ms | 24 / 8464.0 ms |
| LLM answers valid | – | – | 100.0% | 100.0% |

| fault | no healing: recovered · MTTR med | rule-based: recovered · MTTR med | AI (LLM): recovered · MTTR med | hybrid (rules + LLM): recovered · MTTR med |
|---|---|---|---|---|
| crash | 0.0% · – | 100.0% · 8.55 s | 100.0% · 15.8 s | 100.0% · 9.02 s |
| latency | 0.0% · – | 100.0% · 10.21 s | 100.0% · 19.52 s | 100.0% · 18.85 s |
| error_burst | 0.0% · – | 100.0% · 9.54 s | 100.0% · 18.48 s | 100.0% · 18.51 s |
| memory_leak | 0.0% · – | 100.0% · 6.08 s | 100.0% · 19.28 s | 100.0% · 6.04 s |
| dependency_down | 0.0% · – | 100.0% · 19.24 s | 100.0% · 20.09 s | 100.0% · 18.48 s |
| bad_config | 0.0% · – | 100.0% · 8.23 s | 100.0% · 18.59 s | 100.0% · 8.9 s |
