// A hand-made example episode for Asha's CMPE 294 proposal, "Reliability of
// Large Language Model-Generated Unit Tests", used in demos.
//
// The passage text is the proposal's own wording, and the retrieval scores are
// real: each claim was run through `retrieval.retrieve` on the PDF as split by
// the ingestion parser. The two-host script, the verification labels, and the
// reasons are written by hand, and no verifier has run, so support scores are
// left empty. Present it as an example of the output, not as generated output.
import type {
  ClaimEvidence,
  DocumentSummary,
  EpisodeView,
  EvidencePassage,
  ScriptSegment,
} from "@/types/api";
import { stepOf } from "./episode";

const TITLE = "Reliability of Large Language Model-Generated Unit Tests";

export const proposalDocument: DocumentSummary = {
  document_id: "doc-proposal",
  title: TITLE,
  pages: 3,
  sections: 1,
  status: "ready",
  stage: null,
  error_code: null,
  passages_indexed: 5, // the parser's body chunks; references are excluded
  latest_episode: null,
};

const PARAGRAPHS = {
  "proposal-c2": {
    paragraph: 3,
    text: "Even though large language models can help developers create tests quickly, the results may not always be trustworthy. AI-generated tests may not compile, may contain incorrect assertions, or may miss unusual inputs and edge cases. Schäfer et al. tested TestPilot on 25 JavaScript packages and found good coverage, but some tests did not work and needed repair [2]. Tang et al. compared tests made by ChatGPT with tests made by EvoSuite, a search-based testing tool. They looked at correctness, readability, code coverage, and bug detection [4]. This shows that high coverage alone does not mean that a test suite is reliable. Fakhoury et al. found that a test-driven approach helped users evaluate AI-generated code more accurately [3]. These results show that people still need to review generated tests.",
  },
  "proposal-c3": {
    paragraph: 4,
    text: "Some ideas have been suggested to make LLM-generated tests better. These include giving models source code, documentation, examples, and error messages; using language models with traditional testing tools; and using test-driven workflows [1]-[4]. Language models have also been used to repair broken test cases. Yaraghi et al. developed TaRGET and tested it with TaRBench, which contains 45,373 broken test repairs from 59 open-source projects [5]. However, an exact-match repair does not always mean that the repaired test is correct [5]. Different programming languages, datasets, prompts, and evaluation measures make it difficult to compare study results.",
  },
  "proposal-c4": {
    paragraph: 5,
    text: "For my research paper, I plan to review studies about the reliability of LLM-generated unit tests. I will compare the testing methods, datasets, evaluation measures, and findings. I will look at whether tests compile and run, whether they are correct, how much code they cover, how well they find bugs, and whether people review them. I will not conduct a new experiment. Instead, I will analyze existing studies to identify problems such as limited benchmarks and programming-language coverage. The results could help developers and researchers use language models more carefully in software testing.",
  },
} as const;

type ChunkId = keyof typeof PARAGRAPHS;

const passage = (chunkId: ChunkId, score: number): EvidencePassage => ({
  chunk_id: chunkId,
  text: PARAGRAPHS[chunkId].text,
  score,
  page: 2,
  section_id: TITLE,
  section_title: TITLE,
  paragraph: PARAGRAPHS[chunkId].paragraph,
  document_id: proposalDocument.document_id,
});

const spanOf = (chunkId: ChunkId, cited: string): [number, number] => {
  const start = PARAGRAPHS[chunkId].text.indexOf(cited);
  if (start < 0) throw new Error(`"${cited}" is not in ${chunkId}`);
  return [start, start + cited.length];
};

interface Claim {
  id: string;
  text: string;
  chunkId: ChunkId;
  retrieval: number; // real top retrieval score for the claim's text
  cited: string;
  hedged?: boolean;
  reason: string;
}

const CLAIMS: Claim[] = [
  {
    id: "pr-0101",
    text: "The proposal points out that AI-generated tests may not compile, may contain incorrect assertions, or may miss edge cases.",
    chunkId: "proposal-c2",
    retrieval: 0.61,
    cited: "AI-generated tests may not compile, may contain incorrect assertions, or may miss unusual inputs and edge cases",
    reason: "The passage lists the same three ways generated tests fail.",
  },
  {
    id: "pr-0201",
    text: "Schäfer and colleagues tested TestPilot on 25 JavaScript packages and found good coverage, but some tests needed repair.",
    chunkId: "proposal-c2",
    retrieval: 0.7,
    cited: "Schäfer et al. tested TestPilot on 25 JavaScript packages and found good coverage, but some tests did not work and needed repair",
    reason: "The study, the number of packages, and the outcome match the passage.",
  },
  {
    id: "pr-0202",
    text: "A comparison with EvoSuite suggests that high coverage alone does not make a test suite reliable.",
    chunkId: "proposal-c2",
    retrieval: 0.6,
    cited: "This shows that high coverage alone does not mean that a test suite is reliable",
    hedged: true,
    reason: "The proposal draws this conclusion from one comparison, so the claim keeps it as a suggestion.",
  },
  {
    id: "pr-0203",
    text: "TaRBench contains 45,373 broken test repairs from 59 open-source projects.",
    chunkId: "proposal-c3",
    retrieval: 0.73,
    cited: "TaRBench, which contains 45,373 broken test repairs from 59 open-source projects",
    reason: "Both numbers match the passage exactly.",
  },
  {
    id: "pr-0301",
    text: "The research will review existing studies rather than run a new experiment.",
    chunkId: "proposal-c4",
    retrieval: 0.43,
    cited: "I will not conduct a new experiment. Instead, I will analyze existing studies",
    reason: "The passage says the work analyzes existing studies and runs no new experiment.",
  },
  {
    id: "pr-0302",
    text: "It will compare whether tests compile and run, whether they are correct, how much code they cover, how well they find bugs, and whether people review them.",
    chunkId: "proposal-c4",
    retrieval: 0.63,
    cited: "I will look at whether tests compile and run, whether they are correct, how much code they cover, how well they find bugs, and whether people review them",
    reason: "All five criteria appear in the passage.",
  },
];

const byId = Object.fromEntries(CLAIMS.map((c) => [c.id, c])) as Record<string, Claim>;

type Sentence = ScriptSegment["turns"][number]["sentences"][number];
const claim = (id: string): Sentence => ({
  text: byId[id].text,
  kind: "claim",
  evidence_ids: [byId[id].chunkId],
});
const line = (text: string, kind: Sentence["kind"]): Sentence => ({
  text,
  kind,
  evidence_ids: [],
});

const SEGMENTS: EpisodeView["segments"] = [
  {
    segment_id: "item-01",
    item_id: "item-01",
    topic: "Why AI-written tests need checking",
    status: "APPROVED",
    attempt: 0,
    turns: [
      {
        speaker: "host_b",
        sentences: [
          line("Language models can already write unit tests, so what's the catch?", "question"),
        ],
      },
      {
        speaker: "host_a",
        sentences: [
          line(
            "In general, an assertion is the check inside a test that decides whether it passes.",
            "background"
          ),
          claim("pr-0101"),
        ],
      },
    ],
  },
  {
    segment_id: "item-02",
    item_id: "item-02",
    topic: "What earlier studies found",
    status: "APPROVED",
    attempt: 1,
    turns: [
      { speaker: "host_a", sentences: [claim("pr-0201")] },
      {
        speaker: "host_b",
        sentences: [line("So good coverage isn't the whole story?", "question")],
      },
      { speaker: "host_a", sentences: [claim("pr-0202"), claim("pr-0203")] },
    ],
  },
  {
    segment_id: "item-03",
    item_id: "item-03",
    topic: "What this research will do",
    status: "APPROVED",
    attempt: 0,
    turns: [
      { speaker: "host_a", sentences: [claim("pr-0301")] },
      {
        speaker: "host_b",
        sentences: [line("And what will it measure?", "question")],
      },
      { speaker: "host_a", sentences: [claim("pr-0302")] },
    ],
  },
];

// Where each claim sits in the script, to link checks to sentences.
const REFS: Record<string, [string, number, number]> = {
  "pr-0101": ["item-01", 1, 1],
  "pr-0201": ["item-02", 0, 0],
  "pr-0202": ["item-02", 2, 0],
  "pr-0203": ["item-02", 2, 1],
  "pr-0301": ["item-03", 0, 0],
  "pr-0302": ["item-03", 2, 0],
};

export function proposalEpisode(overrides: Partial<EpisodeView> = {}): EpisodeView {
  return {
    episode_id: "ep-proposal",
    run_id: "r-5b2e",
    status: "COMPLETED",
    error_code: null,
    profile: "student",
    mode: "quick_brief",
    format: "two_host",
    document: proposalDocument,
    progress: { items_total: 3, items_done: 3, current_item_id: null },
    plan: SEGMENTS.map((s, i) => ({
      item_id: s.item_id,
      order: i + 1,
      topic: s.topic,
      role: "explain",
    })),
    segments: SEGMENTS,
    script_version: 2,
    checks: CLAIMS.map((c) => ({
      claim_id: c.id,
      status: c.hedged ? "partial" : "supported",
      hedged: Boolean(c.hedged),
      support_score: null, // no verifier has run on this example
      reason: c.reason,
      sentence_ref: {
        segment_id: REFS[c.id][0],
        turn_index: REFS[c.id][1],
        sentence_index: REFS[c.id][2],
      },
    })),
    evidence: Object.fromEntries(
      (Object.keys(PARAGRAPHS) as ChunkId[]).map((id) => [
        id,
        passage(id, Math.max(...CLAIMS.filter((c) => c.chunkId === id).map((c) => c.retrieval))),
      ])
    ),
    audio: null,
    rejected: [],
    removed_claims: [
      {
        segment_id: "item-03",
        text: "The study will build a new benchmark of AI-generated unit tests.",
        reason: "The proposal says it will not run a new experiment.",
      },
    ],
    updated_at: "2026-12-04T17:00:00Z",
    ...overrides,
  };
}

export const proposalAtStep = (step: number) => stepOf(proposalEpisode(), step);

export const proposalClaimEvidence: Record<string, ClaimEvidence[]> = Object.fromEntries(
  CLAIMS.map((c) => [
    c.id,
    [
      {
        evidence: passage(c.chunkId, c.retrieval),
        retrieval_score: c.retrieval,
        support_score: null,
        bbox: null,
        cited_span: spanOf(c.chunkId, c.cited),
      },
    ],
  ])
);

// Uploads whose file name matches use this example instead of the default one.
export const isProposal = (title: string) => /reliability|unit test/i.test(title);
