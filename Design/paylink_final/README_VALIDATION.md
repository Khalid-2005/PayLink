# PayLink Phase 1 Design Pack – Revision Notes

This package contains six editable source diagrams. Five are Mermaid `.mmd` files and the Use Case diagram is PlantUML `.puml` because Mermaid does not provide a standard UML Use Case diagram syntax.

## Files
- `Use_Case_Diagram.puml`
- `Domain_Class.mmd`
- `ER_Diagram.mmd`
- `State_Diagram.mmd`
- `Sequence_diagram_Pay_a_Bill.mmd`
- `Sequence_diagram_Refund_a_Failed_Payment.mmd`

## Main corrections
- Corrected inheritance direction: `User` is the parent of `Customer`, `Agent`, `SupportEmployee`, and `Admin`.
- Corrected fee strategy inheritance: `FeeCalculationStrategy` is the parent of `FixedFee`, `PercentageFee`, and `TieredFee`.
- Removed duplicated wallet account-blocking responsibility from the class model.
- Made service-to-fee-rule relationship effective-dated and one-to-many.
- Added explicit biller adapter abstractions and factory to the class model.
- Replaced ambiguous `unreconciled` state transition with confirmed failure evidence; Unknown retains the funds hold.
- Added explicit 10-second timeout, Unknown state, 1/5/15-minute re-query schedule, TopUpNet callback path, callback deduplication, and idempotent hold capture/release in payment sequences.
- Removed unsupported AquaCo REST/GET status endpoint assumption. Any status inquiry must be supported by an agreed biller-specific mock contract; settlement reconciliation remains the evidence source where no status operation is specified.
- Removed `max_fee` from the fee-rule model. Mobile top-up remains 1.5% with a minimum of EGP 1 and no maximum specified in the assignment.
- Documented ledger/refund integrity constraints without making a separate LedgerAccount table or double-entry accounting an assignment requirement.
- Separated failed-payment hold release from FR-27 refund of a completed payment.

## Validation status
- Source-level review and structural checks were performed.
- Mermaid CLI and PlantUML renderer were not available in the execution environment; therefore rendered-image validation is **not claimed**. Render all five Mermaid files and the PlantUML file in GitHub/VS Code or another renderer before final submission.
- The diagrams are design artifacts, not proof that the corresponding application behavior has been implemented or tested.

## Important team decision
The requirements document defines TopUpNet asynchronous callbacks and Unknown payment re-queries. For billers whose status-query operation is not specified (notably AquaCo), the team must agree and document a mock adapter contract before treating a status inquiry as implemented. Do not invent a production endpoint or protocol operation.
