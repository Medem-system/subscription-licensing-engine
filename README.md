# MEDEM — Subscription & Licensing Engine

**Portfolio Preview v0.2** · Elen Medem — Product Architecture & AI-assisted Engineering

![MEDEM Innovation Lab. Subscription & Licensing Engine. Portfolio Preview v0.2.](design/project-card.png)

A B2B reporting workspace has three seats on Starter. Its owner wants a fourth today. This sandbox calculates the upgrade price, records exactly what the owner accepted, and makes the extra seats available after payment settles locally. The provider can capture money while the app is down. Both records must still agree after recovery.

[Architecture and lifecycle](design/architecture.md) · [Test evidence](evidence/README.md) · [Local walkthrough](#reproduce-the-preview) · [Roadmap](#roadmap)

## Product Leadership & Architecture Competencies

I own the product decisions for this preview. For a customer moving from three seats to ten, I defined which price the customer accepts, how to prorate the remaining term and when the fourth seat becomes usable. The purchase receipt fixes the agreed term. A confirmed settlement activates the entitlement.

I required the ledger, payment movement and license history to agree after a retry or a crash. I reviewed those records before accepting the purchase and upgrade workflows. Codex implemented the scoped changes and ran the checks. The public v0.2 release contains 41 verified files. All payments are synthetic. [Release snapshot](https://github.com/Medem-system/subscription-licensing-engine/releases/tag/portfolio-preview-v0.2) · [Recorded evidence](evidence/README.md)

## Follow the money

| Offer | Monthly price | Active seats | Included capabilities |
|---|---:|---:|---|
| Starter | €19 | 3 | Reports and CSV export |
| Professional | €49 | 10 | Reports and CSV export |
| Enterprise | €149 | 50 | Reports, CSV export and scheduled-report permission |

The owner accepts Starter on April 30 at 23:59 UTC. The term ends May 30 at 23:59 UTC. On May 15 at the same clock time, 15 of the 30 anchored billing days remain. The Professional adjustment is **(4900 − 1900) × 15 / 30 = 1500 cents**. A partial remaining day counts as a full day. At 23:58:59 the price was €16. A quote expires at the earliest of five minutes, the next day boundary and the term end. Timely consent fixes the price. All money uses integer cents with one final half-up rounding.

| Accepted scenario | Posted now | Total for the term | Confirmed capacity |
|---|---:|---:|---:|
| Starter purchase | €19 | €19 | 3 seats |
| Starter → Professional | €15 | €34 | 10 seats |
| Professional → Enterprise at the same remaining-day fraction | €50 | €84 | 50 seats |

Three successful movements appear in both ledgers. A declined adjustment produced no capture. The initial subscription still identifies Starter, the latest paid license identifies Enterprise, and its catalog rate is €149/month. The preview collects no renewal. [Sequential database snapshot](evidence/gate2/sequential.json)

## Product decisions

Elen Medem defined the reporting-workspace customer, the three offer tiers, the exact purchase anchor, pricing rules and release criteria. She required process-loss evidence at both database handoffs before accepting Paid Workspace. For upgrades she reviewed the initial-versus-confirmed offer distinction, the ledger totals and the retained license history. Codex implemented the scoped Python modules and migrations, exercised the failure paths and assembled the evidence. The owner accepted both slices for this sandbox.

* **Customer consent.** The purchase receipt fixes the exact term end. A delayed confirmation cannot move it. Confirmed cash after that end opens an exception.
* **Financial integrity.** An operation key follows an intent across retries. A distinct delivery ID for the same provider movement cannot create another posting.
* **Access control.** The workspace owner manages purchases and seat allocation. Tenant membership, role, confirmed capacity and effective dates govern each decision. The API demonstrates capability decisions for a fictional reporting product.
* **Operational scope.** Two PostgreSQL databases commit independently. A locally invoked worker drains claimable operations and exits. Recovery from process loss can require another invocation after the ten-second lease.

## Verified baseline

The accepted suite contains **15 distinct automated tests**. Two recorded runs on the same Mac passed all 15, in 32.90 s and 31.06 s. The suite combines PostgreSQL and loopback HTTP integration scenarios with a focused pricing arithmetic test. A controlled SIGKILL left one captured upgrade outstanding locally. Restart completed the €28.06 adjustment once. A migration test loaded a prior paid workspace, applied the migration twice and checked its original financial rows, seat and access. [Logs, financial evidence and scope](evidence/README.md)

## Reproduce the preview

Use Python 3.13, PostgreSQL 16 with its server tools and pg_config on PATH, Bash and an unprivileged local account. Choose a short checkout path for the PostgreSQL Unix socket. The recorded environment used Python 3.13.12 and PostgreSQL 16.16. Run from the repository root.

```sh
python3.13 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.lock
bash scripts/postgres.sh start
python -m pytest -q tests
python -m demo.gate2 > walkthrough.json
bash scripts/postgres.sh stop
```

The walkthrough provisions a new synthetic database pair, starts a loopback HTTP server, submits purchase and upgrade commands, replays a movement and checks access to the fourth seat. It records HTTP responses and both database snapshots. Each run generates new IDs. Match amounts, state and movement references within the same run.

## Roadmap

**In this release:** versioned offers, consent and purchase, adjustment quotes, sequential upgrades, financial posting, capability checks, seat limits, tenant isolation, event replay, crash recovery and populated-schema migration.

**Subsequent work:** Renewal & Grace Period is developed separately from this release. Downgrade, cancellation, refunds, full transaction reconciliation and an operator dashboard are later milestones. Full MVP v1.0 remains a future release.

The preview uses synthetic identities and a local payment simulator. The test record covers one machine. Independent execution in another environment remains open.

*Human vision. AI execution. Verified results.*
