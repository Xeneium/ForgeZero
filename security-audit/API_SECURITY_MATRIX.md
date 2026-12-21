# API security matrix

| Surface | Operations | Authentication and concerns |
| --- | --- | --- |
| Local CLI | status, doctor, rehearsal, packaging, official runner | OS process access; live commands require explicit switches |
| BAND SDK REST | agent identity, room, participant and message operations | User or agent credential; vendor-side object authorization not verified |
| BAND WebSocket | room event subscriptions | Scoped agent credentials; FZ-02 and FZ-03 |
| Groq SDK | model inference | API key and configured HTTPS origin; FZ-04 and FZ-07 |
| Docker CLI | build, run, inspect, cleanup | Local daemon access; FZ-01 |
| Local SQLite/files | run state and deduplication | Filesystem permissions; multi-tenant isolation not established |

Provider HTTP methods and routes were not independently enumerated. No project-owned web endpoint was found in reviewed code; inventory is incomplete.

