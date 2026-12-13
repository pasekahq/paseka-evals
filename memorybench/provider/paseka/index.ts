/**
 * Paseka garden provider.
 *
 * Every container gets its own clean Paseka memory stack (paseka-memory archive + paseka-garden with
 * the local embedder), started by the helper `pstack.py` (PASEKA_PSTACK). Ingest puts each message
 * of a session into the archive as one item dated by the session; indexing runs the stock night
 * gardener `paseka-engine night` (stage c sorts the history into facts through the model, stage d
 * judges new facts against earlier ones), whose model turns `pstack.py night --record` appends to the
 * container's `night/cassette.jsonl`; search is the garden's C7 `search` over its Unix socket.
 *
 * The model sees the facts as the engine's `garden_search` tool returns them. Each result also
 * carries `_item` (the external id of the archive item the fact cites, e.g. `conv-26-session_3/D3:5`)
 * and `_latency_ms`, which formatContext drops, for retrieval metrics against the benchmark's
 * evidence annotations.
 */
import { execFile } from "node:child_process"
import { createHash } from "node:crypto"
import { existsSync, mkdirSync, readFileSync, writeFileSync, appendFileSync } from "node:fs"
import { join } from "node:path"
import http from "node:http"
import { promisify } from "node:util"
import type {
  Provider,
  ProviderConfig,
  IngestOptions,
  IngestResult,
  SearchOptions,
} from "../../types/provider"
import type { ProviderPrompts } from "../../types/prompts"
import type { UnifiedSession } from "../../types/unified"
import { logger } from "../../utils/logger"
import { buildDefaultAnswerPrompt } from "../../prompts/defaults"

const run = promisify(execFile)

const ROOT = process.env.PASEKA_EVAL_ROOT || join(process.env.HOME ?? "", ".local/state/paseka/evals/memory-v0.2-2026-12")
const PSTACK = process.env.PASEKA_PSTACK || join(ROOT, "adapter", "pstack.py")
const RUN_DIR = process.env.PSTACK_RUN || `/run/user/${process.getuid?.() ?? 1001}/pe`

interface GardenFact {
  fact: string
  entity: string
  valid_from: number
  valid_to?: number
  source_ref: string
  score: number
  fact_id?: string
  kind?: string
  domain?: string
  source_kind?: string
  expires_at?: number
  proof_count?: number
  pinned?: boolean
  recheck_before_acting?: boolean
  unprocessed?: boolean
  disputed?: boolean
  conflicts_with?: string
  _item?: string | null
  _latency_ms?: number
}

function tagDir(tag: string): string {
  return join(ROOT, "containers", tag)
}

function socketOf(tag: string, name: string): string {
  const h = createHash("sha1").update(tag).digest("hex").slice(0, 10)
  return join(RUN_DIR, h, name)
}

async function pstack(args: string[], timeoutMs = 3_600_000): Promise<any> {
  const { stdout } = await run("python3", ["-I", PSTACK, ...args], {
    timeout: timeoutMs,
    maxBuffer: 64 * 1024 * 1024,
  })
  return JSON.parse(stdout.trim().split("\n").pop() || "{}")
}

function post(socketPath: string, method: string, body: unknown): Promise<any> {
  const data = JSON.stringify(body)
  return new Promise((resolve, reject) => {
    const req = http.request(
      {
        socketPath,
        path: `/v1/${method}`,
        method: "POST",
        headers: { "content-type": "application/json", "content-length": Buffer.byteLength(data) },
        timeout: 60_000,
      },
      (res) => {
        const chunks: Buffer[] = []
        res.on("data", (c) => chunks.push(c))
        res.on("end", () => {
          const text = Buffer.concat(chunks).toString("utf8")
          if (res.statusCode !== 200) reject(new Error(`${method}: ${res.statusCode} ${text.slice(0, 300)}`))
          else resolve(JSON.parse(text))
        })
      }
    )
    req.on("error", reject)
    req.on("timeout", () => req.destroy(new Error(`${method}: timeout`)))
    req.end(data)
  })
}

/** LoCoMo sessions are `<sample>-session_<n>`; their turns are D<n>:<i> in the evidence annotations */
function messageKey(sessionId: string, index: number): string {
  const m = sessionId.match(/-session_(\d+)$/)
  return m ? `D${m[1]}:${index + 1}` : `m${index + 1}`
}

function sessionTime(session: UnifiedSession): number | undefined {
  const d = session.metadata?.date as string | undefined
  if (!d) return undefined
  const t = Date.parse(d)
  return Number.isNaN(t) ? undefined : t / 1000
}

function rfc3339(unix: number): string {
  return new Date(unix * 1000).toISOString().replace(/\.\d{3}Z$/, "Z")
}

/** One fact as the engine's garden_search tool renders it (crates/engine/src/tools/garden.rs `fact`) */
function toolFact(f: GardenFact): Record<string, unknown> {
  const o: Record<string, unknown> = {}
  if (f.fact_id) o.ref = f.fact_id
  o.fact = f.fact
  o.entity = f.entity
  if (f.kind) o.kind = f.kind
  if (f.domain) o.domain = f.domain
  o.valid_from = rfc3339(f.valid_from)
  if (f.valid_to !== undefined) o.valid_to = rfc3339(f.valid_to)
  o.source_ref = f.source_ref
  if (f.source_kind) o.source_kind = f.source_kind
  if (f.expires_at !== undefined) o.expires_at = rfc3339(f.expires_at)
  if (f.proof_count !== undefined) o.proof_count = f.proof_count
  for (const k of ["pinned", "recheck_before_acting", "unprocessed", "disputed"] as const) {
    if (f[k]) o[k] = true
  }
  if (f.conflicts_with) o.conflicts_with = f.conflicts_with
  o.score = f.score
  return o
}

function toolOutput(context: unknown[]): Record<string, unknown> {
  return { success: true, facts: (context as GardenFact[]).map(toolFact) }
}

export const PASEKA_PROMPTS: ProviderPrompts = {
  // Benchmarks with their own answer prompt (LoCoMo) get the tool output as its memories
  formatContext: (context: unknown[]) => JSON.stringify(toolOutput(context)),
  // Others (LongMemEval) get the harness's default prompt over the same tool output
  answerPrompt: (question: string, context: unknown[], questionDate?: string) =>
    buildDefaultAnswerPrompt(question, [toolOutput(context)], questionDate),
}

export class PasekaProvider implements Provider {
  name = "paseka"
  prompts = PASEKA_PROMPTS
  concurrency = { default: 1, ingest: 3, indexing: 3, search: 1, answer: 3, evaluate: 3 }

  private started = new Set<string>()
  private itemIndex = new Map<string, Map<string, string>>()

  async initialize(_config: ProviderConfig): Promise<void> {
    mkdirSync(join(ROOT, "containers"), { recursive: true })
    logger.info(`Initialized Paseka provider (root ${ROOT})`)
  }

  private async up(tag: string, roles?: string[]): Promise<void> {
    if (this.started.has(tag) && existsSync(socketOf(tag, "garden.sock"))) return
    const args = ["up", tag]
    if (roles?.length) args.push("--roles", roles.join(","))
    await pstack(args, 300_000)
    this.started.add(tag)
  }

  async ingest(sessions: UnifiedSession[], options: IngestOptions): Promise<IngestResult> {
    const tag = options.containerTag
    const roles = new Set<string>()
    const lines: string[] = []
    const ids: string[] = []
    for (const s of sessions) {
      const t0 = sessionTime(s)
      s.messages.forEach((m, i) => {
        const who = (m.speaker as string) || m.role
        roles.add(who)
        const externalId = `${s.sessionId}/${messageKey(s.sessionId, i)}`
        ids.push(externalId)
        lines.push(
          JSON.stringify({
            external_id: externalId,
            who,
            at: t0 === undefined ? undefined : t0 + i * 30,
            text: m.content,
          })
        )
      })
    }
    // A container's roles are fixed at its first ingest (LoCoMo: its two speakers)
    const cfg = join(tagDir(tag), "paseka.toml")
    const first = !existsSync(cfg)
    if (!first && !this.started.has(tag)) await this.up(tag)
    if (first) {
      const speakers = sessions[0]?.metadata
      const all =
        speakers?.speakerA && speakers?.speakerB
          ? [speakers.speakerA as string, speakers.speakerB as string]
          : [...roles, "user", "assistant"].filter((v, i, a) => a.indexOf(v) === i)
      await this.up(tag, all)
    }
    const file = join(tagDir(tag), `put-${Date.now()}-${process.pid}.jsonl`)
    writeFileSync(file, lines.join("\n") + "\n")
    await pstack(["put", tag, file], 600_000)
    return { documentIds: ids }
  }

  async awaitIndexing(_result: IngestResult, containerTag: string): Promise<void> {
    await this.up(containerTag)
    const cassette = join(tagDir(containerTag), "night", "cassette.jsonl")
    let out: any
    try {
      out = await pstack(["night", containerTag, "--record", cassette], 6 * 3_600_000)
    } catch (e: any) {
      // Exit 3 with proxy.exit 3: the recording lacks some turns, the night itself ran
      const night = e?.code === 3 ? JSON.parse(String(e.stdout).trim().split("\n").pop() || "{}") : {}
      if (night.proxy?.exit !== 3) throw e
      logger.info(
        `Night for ${containerTag}: ${night.proxy.unrecorded} request(s) not recorded in ${cassette}; see ${night.proxy.unrecorded_file}`
      )
      out = night
    }
    const runs = out.runs || []
    logger.info(
      `Night for ${containerTag}: ${runs.length} run(s); last: ${(runs[runs.length - 1]?.stderr || "").trim().slice(0, 300)}`
    )
    if (runs.some((r: any) => r.exit !== 0 && r.exit !== 3)) {
      const bad = runs.find((r: any) => r.exit !== 0)
      if (bad && !/done/.test(bad.stderr)) throw new Error(`night failed: ${bad.stderr}`)
    }
  }

  private items(tag: string): Map<string, string> {
    let m = this.itemIndex.get(tag)
    if (!m) {
      m = new Map()
      const f = join(tagDir(tag), "items.jsonl")
      if (existsSync(f)) {
        for (const line of readFileSync(f, "utf8").split("\n")) {
          if (!line.trim()) continue
          const o = JSON.parse(line)
          m.set(o.id, o.external_id)
        }
      }
      this.itemIndex.set(tag, m)
    }
    return m
  }

  async search(query: string, options: SearchOptions): Promise<unknown[]> {
    const tag = options.containerTag
    await this.up(tag)
    const k = Math.min(Math.max(options.limit || 30, 1), 50)
    const t0 = performance.now()
    const res = await post(socketOf(tag, "garden.sock"), "search", {
      q: query,
      k,
      private: true,
      no_miss: true,
    })
    const latency = performance.now() - t0
    const items = this.items(tag)
    const facts: GardenFact[] = (res.facts || []).map((f: GardenFact) => {
      const ref = f.source_ref || ""
      const id = ref.startsWith("archive:") ? ref.slice(8) : null
      let item: string | null = null
      if (id) {
        item = items.get(id) ?? null
        if (!item) for (const [full, ext] of items) if (full.startsWith(id)) { item = ext; break }
      }
      return { ...f, _item: item, _latency_ms: latency }
    })
    appendFileSync(
      join(tagDir(tag), "search-latency.jsonl"),
      JSON.stringify({ q: query, k, n: facts.length, ms: latency, lexical_only: !!res.lexical_only }) + "\n"
    )
    return facts
  }

  async clear(containerTag: string): Promise<void> {
    await pstack(["down", containerTag])
    this.started.delete(containerTag)
  }
}

export default PasekaProvider
