# SCC transfer notes

Use the EU Standard Contractual Clauses (2021/914) and the UK International Data Transfer Addendum where a restricted transfer occurs.

- Module selection: controller-to-processor for customer data; processor-to-processor for subprocessors.
- Annex I: parties, processing description, competent supervisory authority.
- Annex II: technical/organizational measures — encryption, RBAC, tenant isolation, audit logs, log redaction.
- Annex III: subprocessor list from `/legal/subprocessors`.
- Transfer impact assessment: source region, government-access risk, supplementary measures.

Record the executed module IDs in the compliance file and set `DPA_SIGNED=true` only after approval. This file is not legal advice.
