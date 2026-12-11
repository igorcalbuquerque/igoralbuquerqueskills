# Security and tenant isolation

Instructions in this skill guide the agent. They do not enforce anything. Where the table says "enforced by", the control must exist in the database, the host or the deployment.

| Rule | Enforced by |
|---|---|
| No destructive statement without authorization | database role without those privileges, tool permission prompts |
| No writes to production by default | read-only credentials, network separation |
| Tenant isolation | row policies, per-tenant credentials or schemas |
| No secrets in output | secret manager, log redaction |
| Parameterized queries | code review and static checks, only partly detectable |

## Injection
- Bind values, always. Escaping by hand is not equivalent.
- Identifiers, sort direction, and keywords cannot be bound. Map the request to constants from an allowlist, then use the driver's identifier quoting.
- `LIKE` patterns: bound input can still contain `%` and `_`. Escape them if the user's text is meant literally.
- **Object injection** in document stores: a JSON body placed into a filter lets `{"$ne": null}` through. Require a scalar of the expected type at the boundary.
- Query-string languages in search engines and raw fragments in ORMs (`raw`, `literal`, `text`, `$queryRawUnsafe`) are the same risk under another name.
- Second order: data read back from the database and concatenated into SQL is still untrusted. So is dynamic SQL inside stored procedures.

## Least privilege
- Separate roles: migration (owns objects, runs DDL), application (DML on named tables), read-only (reports, agents, people). The application does not own its tables.
- Grant explicitly and set default privileges for new objects. Remove what `PUBLIC` or default users have.
- Service credentials come from a secret store, differ per environment, and can be rotated without downtime.
- For an agent or analyst use a role that is read-only **in the database**, with statement timeout and row limits. Read-only by instruction is not a control, and a read-only transaction may still call functions with side effects.

## Multi-tenancy

| Model | Isolation | Cost | Fits |
|---|---|---|---|
| Shared tables + tenant column | by policy and by query | lowest | many small tenants |
| Schema or namespace per tenant | by grants and routing | migrations × tenants, catalog growth | tens to hundreds |
| Database or cluster per tenant | strongest, separate restore and keys | highest | few, large or regulated |

With shared tables:
- The tenant id comes from the verified session, never from the request body or URL.
- Enforce in the database where the engine can (row-level security, document-level rules, leading-key IAM conditions). Keep the filter in the query as well, for the index.
- Put the tenant in primary, unique and **foreign** keys. Otherwise a row can point at another tenant's row, and uniqueness errors reveal other tenants' values.
- Pooled connections keep session state. Set the tenant for the transaction only, and test the same connection after commit and after an error.
- Cover the side doors: views, functions that run as their owner, background jobs, exports, caches, search indexes, backups, error messages, counts.
- A missing tenant context must return nothing or fail. It must not mean "all".

## Sensitive data
- Collect less, keep it shorter. Classify columns, then decide on masking, encryption and retention.
- Encryption at rest protects disks, not queries. Field encryption protects against a database reader, and costs search and indexing on that field.
- Passwords need a slow password hash, not encryption. Personal identifiers hashed without a key can be reversed by enumeration.
- Do not copy production data to development without masking. Do not paste real rows into tickets, prompts, test fixtures or logs. Bind parameters in slow query logs are data too.

## Review checklist
- [ ] No value reaches query text. Dynamic identifiers come from an allowlist
- [ ] The role used by the application cannot run DDL, bypass policies or read other schemas
- [ ] Cross-tenant tests cover read, write, guessable ids, and a missing context, run **as the application role**
- [ ] Connections use TLS with certificate verification where the network is shared
- [ ] Errors returned to callers contain no SQL, schema names or other tenants' values

## Sources
- [OWASP: SQL injection prevention](https://cheatsheetseries.owasp.org/cheatsheets/SQL_Injection_Prevention_Cheat_Sheet.html)
- [OWASP: multi-tenant security](https://cheatsheetseries.owasp.org/cheatsheets/Multi_Tenant_Security_Cheat_Sheet.html)
- [OWASP: password storage](https://cheatsheetseries.owasp.org/cheatsheets/Password_Storage_Cheat_Sheet.html)
- [PostgreSQL: row security policies](https://www.postgresql.org/docs/current/ddl-rowsecurity.html)
- [DynamoDB: fine-grained access control](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/specifying-conditions.html)
