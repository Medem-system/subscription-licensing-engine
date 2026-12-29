# Evidence guide

All identifiers and payments here belong to isolated synthetic runs. The two logs retain test case names, outcomes and timings. Local account paths and terminal metadata were omitted from the public extracts.

| Evidence | What to inspect |
|---|---|
| [Original run](first-run.txt) and [clean repeat](clean-repeat.txt) | The same eight Paid Workspace and seven Upgrade & Proration tests passed in both runs. The repeat used a fresh virtual environment, cluster and database pairs on the same Mac. |
| [HTTP walkthrough](gate2/walkthrough.json) | Provider captures €34 while the application temporarily shows €19. After settlement, the local ledger reaches €34 and seat four can be assigned. |
| [Sequential upgrades](gate2/sequential.json) | Three successful captures total €84. Current capacity is 50. The declined adjustment has no movement. |
| [SIGKILL and rollback](gate2/recovery.json) | In this separate 31-day example, the provider has €47.06 and the app €19 after capture and after a forced local rollback. A new worker brings the app to €47.06 with a single Professional grant. |
| [Migration fixture](walkthrough.json) and [test](../tests/test_gate2_migration.py) | The test imports the original paid rows into schema 001, migrates twice and compares every original field. CSV access and a €15 upgrade quote survive migration. |

The staged public source export passed the same 15 tests in 38.63 s in a new local cluster before publication. [Release-candidate run](release-run.txt)

The two-store process-loss scenarios exercise worker failure with PostgreSQL still available. They establish the observed behavior for these cases. Host loss, production identity, real payments and an independently operated environment are outside the evidence.
