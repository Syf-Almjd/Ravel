// Type-level checks, compiled by `npm run typecheck` (tsc --noEmit). A line marked @ts-expect-error must not compile.
// tsconfig.json sets exactOptionalPropertyTypes, so these also hold for an app that sets it.
import { failClosed, RavelApiError, RavelClient, type BatchItem, type Policy, type Verdict } from "../src/index.js";

const ravel = new RavelClient({ baseUrl: "http://127.0.0.1:8080", apiKey: "key", timeoutMs: 2000 });

// An option may be given a value that can be undefined, such as an environment variable.
export const fromEnv = new RavelClient({
  baseUrl: process.env.RAVEL_URL ?? "http://127.0.0.1:8080",
  apiKey: process.env.RAVEL_API_KEY,
  timeoutMs: undefined,
});

export async function uses(): Promise<void> {
  const verdict: Verdict = await ravel.check("text", { direction: "output", policy: "documents" }).catch(failClosed);
  const blocked: boolean = verdict.blocked;
  const forwarded: string = verdict.sanitized_text;
  const safe: number | undefined = verdict.scores.classifier_safe;
  const span: [number, number] | null = verdict.reasons[0]?.span ?? null;
  const spanUtf16: [number, number] | null = verdict.reasons[0]?.spanUtf16 ?? null;
  const items: BatchItem[] = [{ text: "a", policy: { base: "documents", classifier_threshold: 0.3 } }];
  const verdicts: Verdict[] = await ravel.checkBatch(["b", ...items], { direction: "input" });
  const many: Verdict[] = await ravel.checkMany(["c", ...items], { policy: "documents", maxBatch: 32, maxBodyBytes: undefined });
  const policy: Policy = { classifier: false, base: undefined };
  const passages: Policy = { base: "documents", indirect_blocks: true };
  await ravel.check("text", { requestId: undefined, signal: undefined, policy: undefined });
  void [blocked, forwarded, safe, span, spanUtf16, verdicts, many, policy, passages];

  // @ts-expect-error a direction is "input" or "output"
  await ravel.check("text", { direction: "sideways" });
  // @ts-expect-error there is no such preset
  await ravel.check("text", { policy: "lenient" });
  // @ts-expect-error a misspelt policy field is caught at compile time
  await ravel.check("text", { policy: { classifier_treshold: 0.2 } });
  // @ts-expect-error the text is a string
  await ravel.check(42);
  // @ts-expect-error a client needs a base URL
  new RavelClient({ apiKey: "key" });
  // @ts-expect-error maxBatch is a number
  await ravel.checkMany(["d"], { maxBatch: "64" });
}

export function invalidFields(error: unknown): string[] {
  return error instanceof RavelApiError ? (error.details ?? []).map((d) => d.field) : [];
}
