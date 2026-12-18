# Five Design Patterns — Catalogue and Evidence

| Pattern | Real problem | Final implementation | Location |
|---|---|---|---|
| Adapter | ElectroCo JSON, AquaCo SOAP-style XML and TopUpNet asynchronous REST must not leak into payment orchestration | Common structural `BillerAdapter` contract and protocol-specific adapters | `app/integrations/billers/` |
| Factory / Registry | Select and cache an adapter from biller configuration without branching in Payment Service | `BillerGateway` maps normalized biller code to adapter factory | `app/integrations/billers/registry.py` |
| State | Prevent illegal payment transitions and centralize terminal/unknown behavior | Transition table and `transition_payment` | `app/services/payment_state.py` |
| Strategy | Fee rules vary by fixed, percentage, tiered and promotion policies | Fee calculation dispatches by persisted rule type | `app/services/fee_service.py` |
| Chain of Responsibility | Eligibility, limits, velocity and blocked-account checks should remain separable | Risk checks are evaluated in the risk service before payment execution | `app/services/risk_service.py` |

## Evidence records

The entries below are concise project evidence summaries reconstructed from the implementation and review work. They are not verbatim historical transcripts. Replace/add exact original prompts and commit SHAs from the team's own history before claiming historical TDD evidence.

### Adapter
- **Before/problem:** Payment orchestration would otherwise need to understand biller-specific JSON/XML field names, amount units, timeouts and response codes.
- **Before-code illustration (schematic, not a historical source snapshot):** `if biller_code == "ELECTROCO": client.post(...); elif biller_code == "AQUACO": build_soap_xml(...)` inside payment orchestration.
- **AI prompt summary:** Design a small Python adapter contract that normalizes inquiry, payment and status operations while keeping protocol details inside each biller integration.
- **AI answer summary:** A common protocol and one adapter per biller, selected through a registry.
- **Critique:** A generic adapter must not normalize away asynchronous semantics. TopUpNet must return `Unknown` after `accepted` and settle only through an authenticated callback.
- **Final code:** `BillerAdapter`, `ElectroCoAdapter`, `AquaCoAdapter`, `TopUpNetAdapter`, and `BillerGateway`; focused adapter tests.

### Factory / Registry
- **Before/problem:** Service code would select an integration using biller-name conditionals and instantiate clients repeatedly.
- **Before-code illustration (schematic):** `if biller.code == "AQUACO": adapter = AquaCoAdapter(...); else: adapter = ElectroCoAdapter(...)` in each caller.
- **AI prompt summary:** Use a factory/registry keyed by biller code and cache adapter instances.
- **AI answer summary:** A `BillerGateway` maps normalized codes to factories.
- **Critique:** Do not make the registry depend on mutable database state beyond the biller code; keep URL, timeout and secret values in integration configuration.
- **Final code:** `app/integrations/billers/registry.py` with configuration-backed factories and tests.

### State
- **Before/problem:** Ad-hoc status assignments risk illegal transitions and incorrect release of funds on ambiguous outcomes.
- **Before-code illustration (schematic):** direct `payment.status = PaymentStatus.COMPLETED` assignments from multiple service branches.
- **AI prompt summary:** Centralize legal payment transitions and make unknown outcomes preserve wallet holds.
- **AI answer summary:** Transition table and a service that writes history/outbox events.
- **Critique:** Unknown must not be treated as failed; automatic refund is unsafe until biller non-receipt is established.
- **Final code:** `app/services/payment_state.py`, wallet hold capture/release services and payment state tests.

### Strategy
- **Before/problem:** Fixed, percentage, tiered and promotional fees need different calculation policies.
- **Before-code illustration (schematic):** one large conditional block in payment orchestration calculating every fee type.
- **AI prompt summary:** Implement exact Decimal fee calculation with effective dates and promotion precedence.
- **AI answer summary:** Dispatch by persisted fee rule type and return a common calculation result.
- **Critique:** Floating point is unacceptable for money; date boundaries must use the agreed Egypt business date and promotion should override normal rules.
- **Final code:** `app/services/fee_service.py` and fee tests.

### Chain of Responsibility
- **Before/problem:** Eligibility, daily limits, velocity and blocked-account checks should fail with clear reasons and remain independently testable.
- **Before-code illustration (schematic):** nested `if` checks mixed into the payment creation function, with duplicated rejection handling.
- **AI prompt summary:** Separate risk checks into composable rules executed before wallet reservation.
- **AI answer summary:** Risk service evaluates configured checks and stops on the first rejection.
- **Critique:** A chain must not debit/hold funds during evaluation, and every rejection needs a stable code/reason.
- **Final code:** `app/services/risk_service.py` and payment limit/velocity tests.

## Required team evidence still to attach

- Original before-refactor source snapshots or commit links for each pattern.
- Exact AI prompts and raw AI answers where available.
- Named teammate critique/review and approval.
- Failing-test, implementation and cleanup commit SHAs for three TDD features. Do not fabricate these if the Git history does not contain them.
