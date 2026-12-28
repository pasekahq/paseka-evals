# Turn speed: the stand

One command starts a throwaway Paseka of a given build, sends it one message as an invented owner, waits for the end of
the turn and writes one row: how long the whole turn took and where the time went.

```sh
python3 -I turn-speed/stand.py smoke --build DIR (--qb FILE | --gateway SOCK) --out DIR [--work DIR] [--keep]
```

- `--build`: a directory with an unpacked release tarball of paseka.
- `--qb`: the static qb binary. The stand runs its own qbd and qb gateway in front of a scripted model
  (`scripted_model.py`), which answers the turn's requests in order, each a text or tool calls with a fixed delay and
  usage. A request past the script or an unused step fails the run.
- `--gateway`: the socket of a running qb gateway instead. The stand starts no qb, and the turn runs on that gateway's
  model.
- `--out`: where `row.json` goes. A row of an earlier run there is removed first.
- `--work`: where the root is made, by default the temporary directory. A socket path holds 107 bytes, so it is short.
- `--keep`: keeps the root with its configs, logs and trace.

The root holds `HOME`, every config, state, log and socket. The daemons get a fresh environment, without the caller's
`PASEKA_*` variables. The processes and the root are gone after any end, SIGTERM included.

The exit status is 0 only for a completed turn that followed its script. Otherwise stderr names the step that failed and
has the last lines of each daemon's log.

The sandbox of qb's gateway connects to port 443 only, so the scripted model listens there on a free address of
`127.0.0.0/8`. An account other than root needs `sysctl -w net.ipv4.ip_unprivileged_port_start=443`.

## The row

Times named `_s` are seconds; `start_s` and `end_s` count from the submit.

| Field | Meaning |
|---|---|
| `version` | the build identity the engine reports |
| `case` | the case id, `smoke` for this command |
| `outcome` | how the turn ended, as C6 names it: `completed`, `failed`, `interrupted`, ... A turn that does not end in 120 s, or that a signal stops, is `interrupted` |
| `answer` | the final text, or null |
| `error` | null for a good row, else why the turn failed, what left the script, or why the trace could not be read |
| `submitted_at` | Unix time of the submit |
| `wall_s` | from the submit to the turn's last event |
| `requests` | every model request: `start_s`, `end_s`, `input_tokens` (outside the cache), `cache_read_tokens`, `cache_write_tokens`, `output_tokens`, `stop`, `error`; the tokens are null when the request failed before the model counted |
| `tools` | every tool call: `name`, `start_s`, `end_s`, `error` (true or false) |
| `covered_s` | the time covered by `requests`, by `tools` and by `neither`, overlapping intervals counted once |

A turn that was submitted always leaves a row. A stand that fails before that leaves none.

## Differences from a default install

`default/` holds paseka's `deploy/paseka.toml.in` and `deploy/SOUL.md.in` unchanged. `stand_config.py` renders them as
the installer does for profile `full` on Claude, with the programs of `--build`, and applies its list `DIFFERENCES`:

| Key | On the stand | Why |
|---|---|---|
| `engine.detach_after` | 0 | a long turn stays in the foreground, so its end is the end of the work |
| `engine.trace_file` | set | the row is read from it |
| `qb.socket` | the stand's gateway or `--gateway` | |
| `garden.owner` | an invented name | the garden knows its owner |
| `engine.mcp_servers`, `engine.mcp`, `plugins` | absent | the stand runs no plugin host |

The embedder, the hive and the dashboard's qbd bearer, which the installer adds once it has set them up, are left out:
the garden searches by words only. Of paseka's daemons only the garden and the engine run, so a tool that needs the
inbox, the archive or the connectors answers that it cannot reach them. The own qb pins its models, so it reads no list
of models.
