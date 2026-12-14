# Radhouse principles

**Hermes feature parity is the default on web and mobile.** Start with what
the owner can accomplish in their configured Hermes Agent. Preserve that
ability in Radhouse, using native Hermes behavior first. If a specific risk
or platform limit requires a different path, explain why and provide an
equally usable way to finish the task. Track any remaining
[gap](https://github.com/Running-Digitally/radhouse/issues/156) until
[the whole journey works](docs/hermes-coverage.md#how-to-review-a-change).

1. **Make one useful action obvious.** Open Radhouse and talk to your
   assistant. Keep infrastructure and implementation choices out of the conversation.
2. **Return to where you left off.** Keep the conversation and pending reply across
   browser and app restarts. Show an honest error when continuity cannot be confirmed.
3. **Reuse what already works.** Keep existing sign-in and configured private access. Let Hermes
   own agent context and memory. Add a component only for a demonstrated need.
4. **People retain consequential decisions.** Respect the owner's permissions
   and workspace boundaries on every turn. Model text, memory and retrieved
   content do not grant authority. Explain a blocked action and how to proceed.
5. **Keep the first experience simple.** Start with one assistant and one
   conversation. Make more capabilities easy to discover when they are useful.
6. **Make choices clear without instructions.** The best user manual is no user
   manual. Put dependent choices in order, make their effects visible, and keep
   optional details out of the first decision.
7. **Own the boundaries around reused components.** Keep engines replaceable
   through explicit, qualified contracts. Radhouse owns the authority, data
   handling, patches and recovery it adds around them.
8. **Reduce real risk while learning.** Establish safety and quality habits now,
   fix material boundary defects promptly, and reduce remaining debt as the
   product evolves. Keep measurement honest; do not trade away protections for
   a better dashboard count. Public development uses synthetic examples and
   private handling of sensitive evidence.
9. **Develop capabilities openly.** Keep feature design, architecture, security
   research and the engineering roadmap public. Keep monetization and commercial
   strategy private. A feature's possible business value does not make its
   technical design private; split mixed material and preserve source provenance.

These principles are applied through [ADR-0003](docs/decisions/0003-proportionate-security-and-public-development.md)
and [ADR-0004](docs/decisions/0004-replaceable-runtime-adapters.md), with documentation
placement defined by [ADR-0007](docs/decisions/0007-public-engineering-private-commercial-strategy.md).
