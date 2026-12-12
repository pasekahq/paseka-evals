/**
 * Writes the exact answer and judge prompts of a finished run, rebuilt from its checkpoint and
 * search results with the same functions the answer and evaluate phases call (MemoryBench does
 * not store prompts). Output: data/runs/<run>/prompts/<questionId>.{answer,judge}.txt
 *
 *   LONGMEMEVAL_FILE=longmemeval_oracle.json bun run scripts/dump-prompts.ts <runId>
 */
import { mkdirSync, readFileSync, writeFileSync, existsSync } from "node:fs"
import { join } from "node:path"
import { createBenchmark } from "../src/benchmarks"
import { PASEKA_PROMPTS } from "../src/providers/paseka"
import { buildJudgePrompt } from "../src/judges/base"

const runId = process.argv[2]
const runDir = join(process.cwd(), "data", "runs", runId)
const ck = JSON.parse(readFileSync(join(runDir, "checkpoint.json"), "utf8"))
const benchmark = createBenchmark(ck.benchmark)
await benchmark.load()
const byId = new Map(benchmark.getQuestions().map((q) => [q.questionId, q]))
const out = join(runDir, "prompts")
mkdirSync(out, { recursive: true })
let n = 0
for (const [qid, q] of Object.entries<any>(ck.questions)) {
  const uq = byId.get(qid)
  const rf = q.phases.search?.resultFile
  if (!uq || !rf || !existsSync(rf)) continue
  const results = JSON.parse(readFileSync(rf, "utf8")).results || []
  const answer = benchmark.buildAnswerPrompt
    ? benchmark.buildAnswerPrompt(uq, PASEKA_PROMPTS.formatContext!(results))
    : (PASEKA_PROMPTS.answerPrompt as Function)(uq.question, results, q.questionDate)
  writeFileSync(join(out, `${qid}.answer.txt`), answer)
  const hyp = q.phases.answer?.hypothesis
  if (hyp !== undefined) {
    const judge = buildJudgePrompt({
      question: uq.question,
      questionType: uq.questionType,
      groundTruth: uq.groundTruth,
      hypothesis: hyp,
      providerPrompts: PASEKA_PROMPTS,
      promptOverride: benchmark.buildJudgePrompt?.({ question: uq, hypothesis: hyp }),
    } as any)
    writeFileSync(join(out, `${qid}.judge.txt`), judge)
  }
  n++
}
console.log(`wrote prompts of ${n} questions to ${out}`)
