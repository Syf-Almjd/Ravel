// Type-level checks, compiled by `npm run typecheck` (tsc --noEmit). A line marked @ts-expect-error must not compile.
import { failClosed, RavelClient, type BatchItem, type Policy, type Verdict } from "../src/index.js";

const ravel = new RavelClient({ baseUrl: "http://127.0.0.1:8080", apiKey: "key", timeoutMs: 2000 });

export async function uses(): Promise<void> {
  const verdict: Verdict = await ravel.check("text", { direction: "output", policy: "documents" }).catch(failClosed);
  const blocked: boolean = verdict.blocked;
  const forwarded: string = verdict.sanitized_text;
  const safe: number | undefined = verdict.scores.classifier_safe;
  const span: [number, number] | null = verdict.reasons[0]?.span ?? null;
  const items: BatchItem[] = [{ text: "a", policy: { base: "documents", classifier_threshold: 0.3 } }];
  const verdicts: Verdict[] = await ravel.checkBatch(["b", ...items], { direction: "input" });
  const policy: Policy = { classifier: false };
  void [blocked, forwarded, safe, span, verdicts, policy];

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
}
