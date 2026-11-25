"""Agents: one runtime, one tool registry, proposals, autonomy, and one module per capability.

Every capability is a module here (`intake`, `planning`, `sourcing`, `execution`, `invoice_ap`, `monitoring`,
`assistant`); the switches are `capabilities.py`, the gate is `autonomy.py`. WP11 added two:

* `triggers.py` — the planning triggers (a late order, a changed plan, an item below its level, a need date at risk):
  one task each for the planner, a grounded explanation through `planning.py`, nothing bought or reserved.
* `monitoring.py` — the monitoring items (an unconfirmed check, a discrepancy, a draft nobody submitted): plain rules
  that become rows of the exceptions screen, and so one case each by the existing sweep.

**Reserved extension point: the consolidation adviser (WP10 + WP11 11.1), eval E256.** When `sourcing/consolidation*`
and `formulas/consolidation.py` land, the adviser is a capability exactly like planning's: a read-only tool set over the
`consolidation_proposal` (its candidate lines, the options and the engine's figures), `ai_steps/grounded_note.py` for
the words, a decision type `consolidation.explain` (seeded `off` by a migration, switched on by two administrators with
the D54 checks), a recommendation of kind `consolidation` whose basis is the engine's options, and a person's choice.
Nothing of it is built here: no table, no option engine, no cost arithmetic.
"""
