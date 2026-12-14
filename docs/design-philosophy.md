# Design philosophy

Gloves Off connects a coding agent to independent reviewers.
The invoking host verifies the candidates against the actual repository and delivers
the final review. See [the current contract](adversarial-successor.md).

## Evidence determines what survives

Independent reviewers search for concrete failures, challenge hidden assumptions and seek
counterexamples. Their initial answers remain blind to one another. The host tests their claims
against reachable code, surrounding invariants and intended behavior.

A critical singleton can matter more than a repeatedly reported minor issue. Agreement
does not raise severity, create confidence, or decide which claims deserve verification.
The host may merge duplicate descriptions after establishing that they concern one defect.

## Recruitment follows evidence

The bee-colony metaphor is a product goal: discoveries direct further investigation.
A consequential lead can recruit a reviewer to reproduce it, challenge its assumptions,
find counter-evidence or examine a better alternative. The host's own disposition is open
to challenge. Recruitment should change what we know or what we do.

Initial discovery stays independent. Follow-ups disclose the claims and conclusions they
were shown and remain linked to their source evidence. They have explicit budgets and
stopping reasons; unresolved questions survive the budget. Neither repeated agreement
nor repeated disagreement establishes truth or justifies endless rounds.

With [bounded recruitment](bounded-recruitment.md), the host asks one evidence question
at a time within a fixed budget. For example, a reviewer can challenge a disputed
rejection by supplying a counterexample that addresses the host's evidence.

## Keep the mechanism proportionate

The current product is a CLI, an optional MCP surface on the same pipeline, and a shared
host skill. Gloves Off handles discovery, source provenance, private artifacts, identity
metadata, costs and explicit failures. The invoking host already has repository access
and owns verification; a second verification agent framework adds complexity without
established value.

One rival is useful. No quorum, mandatory role pool or grading hierarchy is required.
Targeted recruitment must earn its effort by answering a concrete question. The
[runner contracts](reviewer-runners.md) describe which evidence each reviewer can supply.
Disclose gaps and get approval before changing the selected reviewer.

## What still needs evidence

The old stance experiments motivated protecting singleton findings; they did not establish
that this implementation outperforms a simpler independent review. Evaluate real changes
using verified defects, false positives, missed defects, time and actual cost. Preserve the
failure cases, not only the successful examples. Do not build a benchmark platform before
a small set of manually checked examples answers the immediate question.

Older specs, plans and handoffs are historical records of the previous grading architecture.
Their present-tense claims are superseded by the current contract.
