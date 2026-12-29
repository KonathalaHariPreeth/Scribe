# Scribe Architecture

## Process Boundaries (Target Product)
1. **Python Core (`scribe`)** - Runs in the interactive user's login session. Owns microphone, single loaded speech model, hotkeys, session state, focus snapshots, safe paste decisions, and authenticated loopback WebSocket API.
2. **Desktop Client (Tauri v2, planned M4)** - Owns tray, settings window, and non-activating overlay. Reconnecting never reloads the model or repeats a delivery.

## Session State Machine

~~~mermaid
stateDiagram-v2
  [*] --> idle
  idle --> listening: trigger (M2+)
  idle --> transcribing: file input (M1)
  listening --> transcribing: release / stop
  listening --> cancelled: cancel / lock
  transcribing --> delivering: non-empty final text
  transcribing --> completed: empty / no speech
  transcribing --> failed: engine error
  delivering --> completed: outcome recorded
  delivering --> failed: sink exception
  completed --> idle
  cancelled --> idle
  failed --> idle
~~~

## Type-Mode Sequences (Target M2)

~~~mermaid
sequenceDiagram
  participant U as User
  participant P as PlatformAdapter
  participant S as SessionController
  participant E as SpeechEngine
  participant D as PasteSink
  U->>P: Press hotkey
  P->>S: trigger()
  S->>P: snapshot_target()
  U->>P: Speak & release
  S->>E: transcribe(audio)
  E-->>S: final text
  S->>P: verify_target(snapshot)
  P-->>S: match -> deliver once (paste_sent) / mismatch -> abort (target_changed)
~~~
