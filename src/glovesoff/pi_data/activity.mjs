// Observe Pi's decisions without changing its prompts, tools, retries or stopping rules.
import { appendFileSync } from "node:fs";

export default function activity(pi) {
  const path = process.env.GLOVESOFF_RECEIPT;
  if (!path) throw Error("Missing Gloves Off usage receipt");
  pi.on("turn_end", ({ toolResults, message }) => {
    if (["error", "aborted"].includes(message.stopReason) || !toolResults.length) return;
    const submissions = toolResults.filter(r => r.toolName === "submit_findings");
    const counts = {
      reads: toolResults.filter(r => !r.isError && r.toolName !== "submit_findings").length,
      accepted: submissions.some(r => !r.isError),
      rejected: submissions.filter(r => r.isError).length,
    };
    // Preserve the receipt format. Never log tool arguments, file names or reviewer text.
    appendFileSync(path, "budget " + JSON.stringify(counts) + "\n", { mode: 0o600 });
  });
}
