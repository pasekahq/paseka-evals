/**
 * Context tokens per question at several k, counted exactly as MemoryBench's answer phase counts
 * them (`contextTokens` = tokens of the answer prompt with the top k facts minus tokens of the
 * prompt with none, `countTokens` of the answering model's config), from a finished run's search
 * results. No model call: the count is MemoryBench's local tokenizer. Prints JSON Lines
 * {"run", "questionId", "k", "tokens"}; at the run's own k it equals the answer phase's figure.
 *
 *   LONGMEMEVAL_FILE=longmemeval_oracle.json bun run scripts/context-at-k.ts <runId> [k...]
 */
import { readFileSync, existsSync } from "node:fs"
import { join } from "node:path"
import { createBenchmark } from "../src/benchmarks"
import { PASEKA_PROMPTS } from "../src/providers/paseka"
import { countTokens } from "../src/utils/tokens"
import { getModelConfig } from "../src/utils/models"

const runId = process.argv[2]
const ks = process.argv.slice(3).map(Number)
const runDir = join(process.cwd(), "data", "runs", runId)
const ck = JSON.parse(readFileSync(join(runDir, "checkpoint.json"), "utf8"))
const mc = getModelConfig(ck.answeringModel)
const benchmark = createBenchmark(ck.benchmark)
await benchmark.load()
const byId = new Map(benchmark.getQuestions().map((q) => [q.questionId, q]))

function prompt(uq: any, results: unknown[], questionDate?: string): string {
  return benchmark.buildAnswerPrompt
    ? benchmark.buildAnswerPrompt(uq, PASEKA_PROMPTS.formatContext!(results))
    : (PASEKA_PROMPTS.answerPrompt as Function)(uq.question, results, questionDate)
}

for (const [qid, q] of Object.entries<any>(ck.questions)) {
  const uq = byId.get(qid)
  const rf = q.phases.search?.resultFile
  if (!uq || !rf || !existsSync(rf)) continue
  const results = JSON.parse(readFileSync(rf, "utf8")).results || []
  const base = countTokens(prompt(uq, [], q.questionDate), mc)
  for (const k of ks.length ? ks : [5, 30]) {
    const tokens = Math.max(0, countTokens(prompt(uq, results.slice(0, k), q.questionDate), mc) - base)
    console.log(JSON.stringify({ run: runId, questionId: qid, k, tokens }))
  }
}
