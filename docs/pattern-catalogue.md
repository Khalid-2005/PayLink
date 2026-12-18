# Design Pattern Catalogue

This catalogue maps the five required patterns to the current code. The team should attach the actual AI prompt, initial answer, critique and commit-level before/after evidence for each pattern; those historical facts must not be reconstructed or invented.

| Pattern | Problem addressed | Current implementation | Location |
|---|---|---|---|
| Adapter | Hide protocol differences between billers | Common BillerAdapter contract with ElectroCo/AquaCo adapters | `app/integrations/billers/` |
| Factory | Select the correct adapter from biller configuration | Biller gateway registry/factory | `app/integrations/billers/registry.py` |
| State | Restrict legal payment lifecycle transitions | Explicit transition table and transition service | `app/services/payment_state.py` |
| Strategy | Apply fixed, percentage, tiered and promotion fee policies | Fee calculation strategies/rules | `app/services/fee_service.py` |
| Chain of Responsibility | Run fraud and eligibility checks in sequence | Risk checks composed by the risk service | `app/services/risk_service.py` |

## Evidence required for final review
For each row, add: (1) original problem, (2) code before, (3) exact AI prompt and answer, (4) critique of incorrect/risky/unnecessary suggestions, (5) final code and tests, and (6) commits showing test-first development where applicable.
