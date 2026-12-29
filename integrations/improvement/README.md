# Commission a synthetic Packs calculation

This local adapter lets one trusted caller test the Nexus Packs 1.1 worker.
It accepts observations for the built-in `open-minutes` example. It tests a
proposal against synthetic rows and returns a receipt. It has no provider
grants, starts no server and cannot publish a tool. Other tasks defer to the
caller for review.

## Operator setup

Use a separate private Linux installation for each authenticated caller.
The outer application must select the fixed command and authorise the caller.
Anyone with the same operating system access can affect the same installation.
Keep the directory, interpreter, policy and databases outside the repository.

1. Create a new directory with mode `0700`. Copy `commission`, `commission.py`
   and `verify.py` into it. Make `commission` executable.
2. In this directory, create a Python 3.11 or newer virtual environment called
   `venv`. Install the reviewed `nexus-packs==1.1.0` wheel and dependencies.
   Review the bundled `improve/infer.py`, `improve/previous.py` and the
   `example` function in `improve/policy.py`.
3. Run `venv/bin/python -I -B verify.py`. This makes disposable installations.
   It checks the worker, access rules, replay handling and reusable reads.
4. Run `./commission --init` once at the final path. Expect `outcome=ready`.
   This creates private `state/`, selects the empty `synthetic` profile,
   fixes the threshold at three and disables automatic promotion. Packs
   checks the specific Python executable, scripts and policy before use.

Only expose the fixed `--once` and `--lookup` commands to the application.
Keep `--init` and all Packs administration under operator control.

## Send one request

Pass a UTF-8 JSON line on standard input and close the stream. The request and
response must each fit in 8,192 bytes including the newline. Use opaque IDs.
Keep personal data, source, original inputs, credentials and results out of
requests. The following example trains the fixture. Use a disposable
installation to try it.

```sh
printf '%s\n' '{"format":1,"job":"0123456789abcdef0123456789abcdef","label":"open-minutes","revision":"1","events":[{"event_id":"a","ok":true,"elapsed_ms":20},{"event_id":"b","ok":true,"elapsed_ms":24},{"event_id":"c","ok":true,"elapsed_ms":18}]}' | ./commission --once
printf '%s\n' '{"job":"0123456789abcdef0123456789abcdef"}' | ./commission --lookup
```

Use a 32-character lowercase hexadecimal `job`. Supply 1 to 32 distinct events
per request. Each `event_id` matches `[A-Za-z0-9._-]{1,96}`. Use a Boolean
`ok` and a finite number of milliseconds from zero up to but excluding
2,147,483,648. No additional fields are accepted. Only the label
`open-minutes` and revision `1` are enabled.

Three distinct successes, failures or expensive events can trigger one
worker job. An event is expensive at 1,000 ms. Further observations for the
same rule can return the same tested proposal. Use a new delivery ID for a
new request. Preserve each observation ID when delivering overlapping data.
An exact retry returns the recorded response. A changed job or event using
an existing ID is rejected.

Every response includes `format`, `job`, `outcome` and `published=false`.
An invalid or missing job ID can give `job=null`.

| Outcome | Exit | Meaning |
| --- | --- | --- |
| `candidate` | 0 | A tested proposal. The receipt includes `worker_job`, `program` and `benchmark`. Treat these as evidence only. |
| `defer` | 0 | No proposal. Check `reason` for an unsupported rule, too few observations or a withdrawn binding. |
| `missing` | 0 | Lookup found no receipt. A request may still be waiting to start. |
| `rejected` | 2 | The request is invalid or conflicts with previous evidence. |
| `unknown` | 1 | Check the recorded outcome before taking further action. |

The worker compares three unseen examples. Its timings include process
startup for the reference command. The candidate runs in memory. The
separate recipe test compares two ordinary reads, one batch and one recipe.
It reports local execution times and simulated JSON message sizes separately.

## Recover or stop

Allow 60 seconds. After a timeout, use `--lookup` with the same job ID.
Lookup is read-only. A receipt records the outcome at the time of the job.
It conveys no current permission. If a claim remains unresolved, the adapter
blocks new work. Check the original process and the worker status. Preserve
the state for reconciliation. Do not submit another job to force a retry.

Run the following from the installation directory. The first command checks
the state. The second withdraws the worker and keeps the receipts.

```sh
venv/bin/python -I -B -m nexus_packs --home "$PWD/state" worker status synthetic
venv/bin/python -I -B -m nexus_packs --home "$PWD/state" worker disable synthetic
```

After withdrawal, new requests for the example defer with `binding_changed`.
Keep the previous directory for lookup. For a new approval use a fresh
installation and separate evidence.
