# The experience of giving Radhouse a responsibility

Product proposal, 2 December 2026. First make it easy for an owner to find
yesterday's conversation, open its files and return to an existing follow-up.
The [first product milestone](../../ROADMAP.md#first-product-milestone)
sets out that work. This later trial asks whether an owner can put a concern
down, return later and make a better decision because Radhouse kept up with it.
It extends the existing [standing-assignment design](../proactive-assistance.md)
and [confirmed-commitment workflow](../plans/2026-11-03-confirmed-commitment-followup.md).

## The first encounter should earn the second

Suppose the owner shares a workshop notice and says their reference letter is
expected Thursday. Radhouse can immediately identify the published Friday
deadline, show the passage and explain that this leaves one day of margin. A
natural next question is **“Would you like me to watch for changes to this
deadline?”** Someone who starts with a clear monitoring request can go directly
to its scope and confirmation.

Roman Ugarte describes people trying work they can verify before delegating more.
Alexandr Wang describes people choosing more ambitious work as confidence grows.
Peter Steinberger places user control at the center of the personal agent. In
Radhouse these ideas suggest starting with a useful answer, then letting the owner
choose an enduring responsibility. The guardian angel can also notice that a
second application round opened after the owner missed the first. Both risks and
opportunities should be judged against something the owner actually wants.
[Ugarte and Lauren Tan](https://www.youtube.com/watch?v=y1-9yeYLJUo&t=1117s),
[Wang interview](https://www.davidsenra.com/episode/alexandr-wang),
[Steinberger on OpenClaw](https://openclaw.ai/blog/introducing-openclaw),
[Reddy's keynote](https://www.acmturc.com/2018/keynotes.html).

## One responsibility from first answer through return

| Moment | What the owner sees and can do |
| --- | --- |
| **Offer** | Chat shows the immediate answer and its evidence. **Watch this deadline** opens an editable proposal alongside the answer. Preview the exact public question, what private context stays in Radhouse, how often a check can run, and which changes can notify the owner. **Start watching** and **Just this once** leave different, visible outcomes. |
| **Keep watch** | Once the server confirms activation, show the responsibility in a stable home in Responsibilities. Show the last successful check, source and notification rule. **Change** and **Pause** operate here. If a check fails or covers only part of a notice, say what was last confirmed and what remains unknown. Keep the person's words available during a slow check or retry. |
| **Surface a decision** | A generic phone alert opens the current responsibility after authentication. Lead with “The deadline moved to Wednesday. Your letter is expected Thursday.” Put the organizer's dated passage beside the owner's source for Thursday. Name both viable moves, asking for the letter by Tuesday or seeking an extension. Explain the tradeoff. Offer one relevant next step, such as **Review request**, and an easy way to correct either fact. |
| **Correct or act** | “The letter arrived” updates this responsibility and retires the obsolete recommendation. Show what was saved and offer Undo when reversible. Keep an explicit long-term preference such as “Only alert me when a deadline moves earlier” distinct from a one-time snooze. Reviewing a request leaves it private. Future sending would require the precise recipient, content and a verified outcome. |
| **Return** | A later visit from another device opens the same responsibility. One sentence explains what changed since the last visit and what is still open. Offer **Handled**, **Still waiting**, or **Change the plan** when appropriate. Silence supplies no evidence about the outcome. Paused and finished items remain findable; a stale notification must resolve to their current status. |

Chat is where the owner describes what matters. Responsibilities is where they
can reliably find what is being watched. The strongest reason to show a card is
that a decision, confirmation or durable state change belongs there. A simple
answer can remain a sentence. Keep the same labels and destinations across web
and mobile. Use motion to connect a confirmed save to its destination. Its text
receipt, keyboard focus and screen-reader announcement must work with reduced
motion and without animation. Saved facts, sources and controls such as Pause
should remain usable when inference is unavailable and the application is online.

Cornell's Muse design account supports keeping the interface predictable while
the suggested action adapts. OpenClaw distinguishes using an attachment in a
conversation from attaching it again. Hermes documents a short recap on return.
Dots' Activity and Grok Bot's proposed routines illustrate ways to revisit work
and explicitly accept recurring activity. The CHI human-AI interaction guidelines
support efficient correction, dismissal, explanations and control. These are
design rationales to test in Radhouse.
[Cornell interview](https://www.lennysnewsletter.com/p/how-i-ai-how-meta-designed-muse-with),
[OpenClaw WebChat](https://docs.openclaw.ai/web/webchat),
[Hermes sessions](https://hermes-agent.nousresearch.com/docs/user-guide/sessions#conversation-recap-on-resume),
[Dots Activity](https://openai.com/index/introducing-dots/),
[Grok Bot initiative](https://docs.grok.com/grok-bot/initiative),
[Amershi et al.](https://www.microsoft.com/en-us/research/publication/guidelines-for-human-ai-interaction/),
[W3C on interaction animation](https://www.w3.org/WAI/WCAG22/Understanding/animation-from-interactions.html).

## Proposed two-week pilot

1. **Days 1–2, prototype the handoff.** Walk through one real concern and a
   synthetic changed notice. Start once with a question and once with an explicit
   watch request. Before leaving, ask the owner to explain in their own words
   what is watched, what leaves Radhouse, when an alert could arrive and how to
   stop it. Record where they had to hunt for an item or repeat a fact.
2. **Days 3–7, connect the existing pieces.** Use the authorized commitment,
   opt-in public question, bounded review worker and current authenticated
   notification route. Carry the same item identity through chat, source view,
   correction and mobile return. Verify current authority on read and mutation.
   Use a controlled source to exercise an earlier deadline, a new opportunity,
   an unchanged notice, a partial check and a stopped assignment.
3. **Week 2, test the return.** The owner starts on one device, gets a relevant
   update on another, checks the passage, corrects a fact and opens an old alert
   after restart. Observe whether they can tell what happened and what remains
   open without coaching. Track consequential changes caught in time, misses,
   unnecessary interruptions, manual checks and repeated explanations. Before
   widening access, identify a real missed decision that a named additional
   source would have improved.
