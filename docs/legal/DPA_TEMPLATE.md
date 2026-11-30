# Data Processing Addendum (template)

This template is configuration/evidence for launch readiness. It is **not legal advice** and is not claimed as executed. Fill the controller/processor details, have counsel approve, then set `DPA_SIGNED=true` in production.

## Parties
- Controller: the LeadForge customer identified in the applicable order form.
- Processor: LeadForge operator (legal entity to be inserted before launch).

## Processing details
- Subject matter: B2B lead discovery, verification, enrichment, storage and delivery.
- Duration: term of the subscription plus statutory retention/backup window.
- Nature/purpose: automated prospect research and CRM/webhook delivery at the controller's instruction.
- Data categories: business contact name, role, company, domain, business email/phone, LinkedIn URL, location, source/provenance, interaction status.
- Data subjects: business contacts and customer workspace users.

## Controller obligations
- Provide a lawful basis and notices for collected contacts.
- Use suppression/opt-out tools for do-not-contact requests.
- Configure launch regions and complete DPIA where required.

## Processor obligations
- Process only documented instructions.
- Apply encryption in transit/at rest, least privilege, tenant isolation and audit logging.
- Notify the controller of a personal data breach without undue delay.
- Assist with DSAR access/export/delete/opt-out within the configured SLA (`DSAR_SLA_DAYS`).
- Delete or return data on termination, subject to legal retention and backups.

## Subprocessors
Current list: `/legal/subprocessors`. Material changes are published there before taking effect.

## International transfers
Where GDPR/UK GDPR data leaves its region, use the SCC module set described in `SCC_NOTES.md` and record the transfer assessment.

## Sign-off
- Controller signature: ____________________
- Processor signature: ____________________
- Date: ____________________
