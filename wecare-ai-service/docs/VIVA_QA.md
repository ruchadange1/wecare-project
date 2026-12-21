# Viva / review questions and answers

**What did you build?**
An AI service that automatically investigates a server's TSR diagnostic bundle after upload and
returns a structured summary - current problems, history, background signals, timeline, next
steps - where every finding is linked to the exact source records, and every link is verified.

**Why is this not a chatbot?**
The requirement is an automatic investigation. The upload triggers it; the system asks its own
fixed questions (which events are serious, recent, unusual for this server). No one types a prompt.

**What does "retrieval" mean here, and where is RAG?**
Retrieval means selecting the relevant evidence before summarizing. One TSR has ~1.5 million
characters; 99% of lifecycle events are routine. Our selection (structured filters, keyword rules,
fleet comparison) reduces a TSR to 8-18 evidence items. Retrieval + generation from that evidence is
the RAG pattern; we used the retrieval method that measured best.

**Why no embeddings / vector database?**
We tested them. On verified facts embeddings found 6/8, our rules 8/8. Of 21 new chunks they
surfaced, one mattered - a crash dump - which showed our rules had a gap. We added a crash-dump rule
(now found on 9/11 servers) and embeddings then added nothing. FAISS was unnecessary: ~250 text
chunks per server is searched exactly in under a millisecond.

**How do you prevent hallucination?**
(1) The summarizer only sees selected evidence. (2) It can only cite short keys we give it.
(3) Every cited key is verified: exists, same server, same TSR, exact excerpt present. Invalid
citations are removed, and a finding without valid evidence is dropped. (4) Severity can't exceed
the evidence. (5) Timeline, components, recency and scope are computed in code, not by a model.

**Is there an LLM? Which one, and why?**
Yes: `qwen2.5:3b`, run locally with Ollama. Teqsys has no private LLM endpoint, and a local
model means no customer diagnostic data leaves the machine. It is small (fits 8 GB RAM), so it
is slower and less capable than a hosted model - which is why its output is validated and its
quality measured against the rule-based baseline on the same gold set. Switching to an approved
hosted or private endpoint later is a configuration change.

**The small model missed things - how did you handle that?**
We measured it: alone it found 7 of 11 verified facts (summary recall 0.636), because it reports
only 1-2 findings per server. With the coverage check, the re-run found all 11 (1.0) - measured, not
simulated; 22 findings were added by the rule check. We added a coverage check: any selected evidence the model did not
cite is summarised by the rule engine and added, clearly marked. The LLM adds interpretation;
the rules guarantee completeness. We also caught and fixed a flaw in the first version of the
check (it treated a whole group as covered when only one item was cited).

**Where exactly is RAG?**
Retrieval = evidence selection (15 items from thousands of records). Augmentation = those items
placed in the prompt with strict grounding rules. Generation = the local LLM writes findings,
causes and next steps citing evidence keys. Validation then checks every citation.

**The validator checks citations exist - how do you know the model's sentences are true?**
We measure it: a faithfulness review where each generated statement is judged against the
evidence it cites, giving an unsupported-claim rate. That is a human check because it's a
judgement of meaning, which code cannot reliably do.

**How do you know it works?**
11 facts on 5 servers, each verified by me against its source record: retrieval recall, summary
recall, severity and historical accuracy all 1.0, mean rank 3.7. Separately, none of the 7,089
warning/critical records on all 11 servers was missed. It is a small set: it shows the pipeline
works on these cases, not general accuracy. The evaluation also caught two regressions during development.

**What are current vs historical and server-specific vs fleet-wide?**
Historical = last seen more than 180 days before the TSR was collected. Fleet-wide = seen on at
least 80% of the other servers (only with 5+ servers to compare). This stops old or universal
signals from being presented as today's fault for this server.

**How does it connect to the existing system?**
After the scan marks a TSR clean, the Node backend creates a short-lived download link and calls
the AI service with a shared API key. The AI service runs Apurva's parser unchanged, investigates,
and stores the result; the dashboard drawer polls the backend and renders it.

**What about security?**
API key between services, AWS keys stay in Node, download allow-list, zip-bomb and size limits,
no shell, no raw data in logs, data git-ignored, redaction for any external LLM. The keys that
were committed earlier must be rotated by the company - that is documented as open.

**Limitations?**
Rule-based mode doesn't explain causes; rules were derived from one hardware family; SEL times have
no timezone; small gold set; JSON files inside TSRs aren't parsed.

**Future work?**
LLM synthesis once approved (measured against the same gold set), more gold facts from support
engineers, parsing JSON/nested archives, per-user access control.

**If you were building this for production, what would you change?**
"Detect-then-explain": the rules produce the fixed list of findings (so nothing can be missed by
construction) and the model explains each finding from its own retrieved evidence in short, focused
calls; plus a vendor message-ID knowledge base for detection, a model hosted inside Teqsys's own
cloud account (subject to approval, chosen by running our gold set on it), and a gold set grown from
support-engineer feedback. Run 2 showed the model wrote ~9 of ~31 findings - this redesign uses it
where it adds value.

**So what does the LLM actually do in the final system, and why so little?**
It proposes a possible cause and a check for each finding, shown as "AI suggestion - not verified".
We gave it more responsibility first and measured the result: alone it missed 4 of 11 verified
problems, and when it wrote findings, 12 of 16 of its statements were not supported by the evidence
(wrong "seen on other servers", "persisted" for a one-off event, invented links). For support agents,
a confident wrong statement is worse than none. So facts come from the rules, which we measured as
complete and fully traceable, and the model contributes where an unverified idea is still useful -
behind a guard that removes the kinds of errors we observed. A stronger, company-approved model can
be given more responsibility later, but only after it passes the same tests.

**Isn't that a weaker use of GenAI?**
It's a measured use. Retrieval-augmented generation is still there: evidence is retrieved per finding
and the model generates grounded suggestions from it. What changed is that we don't let unverified
generated text pose as fact.

**How good are the AI suggestions?**
Measured by human review: 7 of 28 were inconsistent with their evidence in the first suggestions run;
almost all were per-server guesses about signals every server shows, or one check pasted onto unrelated
findings. After two rules targeting exactly those patterns, 0 of 12 remaining suggestions were
unsupported - but that is in-sample, because the rules came from the same review. The honest claim is
"the observed failure patterns are removed"; the confirmation is a review on a real TSR not used in development.
