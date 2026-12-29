# Billing and access in Portfolio Preview v0.2

## Components and trust boundaries

```mermaid
flowchart LR
  Owner[Workspace owner] --> API[FastAPI on loopback]
  API --> App[(Application PostgreSQL)]
  Worker[Drain-and-exit worker] <--> App
  Worker --> Simulator[Payment simulator]
  Simulator --> Register[(Provider PostgreSQL)]
  Register -->|Capture and delivery| Worker
  Member[Workspace member] --> Access[Capability check]
  Access --> App
```

The application owns the invoice and license. The separate simulator register establishes whether money moved. Each store has its own transaction boundary. A stored command receipt protects owner retries. Ledger uniqueness protects against repeat effects across different event IDs.

## Subscription lifecycle in this release

```mermaid
stateDiagram-v2
  [*] --> Pending: Owner accepts dated checkout
  Pending --> Active: Verified capture settles in term
  Pending --> Expired: Cash settles after term end
  Active --> Active: Paid upgrade replaces grant
  Active --> Active: Adjustment declined, existing grant retained
  Active --> Expired: Exclusive UTC end reached
```

The original plan identifies the checkout. The latest service-granting settlement identifies the confirmed plan. A capability check also requires the grant to cover the observation instant. The purchase anchor survives each upgrade.

## One adjustment across two databases

```mermaid
sequenceDiagram
  participant O as Owner
  participant A as Application
  participant W as Worker
  participant P as Simulator database
  O->>A: Accept unexpired quote
  A->>A: Commit adjustment invoice and durable intent
  W->>P: Capture using stable operation ID
  P->>P: Commit one movement and delivery
  W->>A: Persist event in inbox
  W->>P: Acknowledge delivery
  W->>A: Verify capture and lock workspace
  A->>A: Commit journal, invoice, grant history and license
  O->>A: Allocate fourth seat
```

A kill after capture leaves the original intent recoverable. Inbox storage precedes delivery acknowledgment. A local settlement failure rolls back the posting and license together. Replaying a successful operation converges on the same movement and grant.
