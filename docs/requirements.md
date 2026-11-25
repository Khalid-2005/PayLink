# PayLink — Requirements Specification

**Document:** `docs/requirements.md`  
**Project:** PayLink Year Work Project  
**Phase:** Phase 1 — Requirements  
**Role owner:** Business Analyst / Requirements Lead  
**Status:** Requirements baseline — approved team decisions incorporated  
**Currency:** Egyptian Pound (EGP)

> **Scope note:** This document contains the PayLink project overview, stakeholders, domain rules, 28 functional requirements with Given/When/Then acceptance criteria, and six measurable non-functional requirements.

---

## 1. Problem Summary

PayLink is a digital bill-payment and wallet backend for customers in Egypt. Customers need to pay electricity, water, mobile top-up, and internet bills through a mobile application or an authorized PayLink agent instead of visiting biller offices. Customers fund a wallet, inquire about bills, review applicable service fees, and authorize payments. PayLink communicates with external billers that use different protocols and response patterns.

The business problem is to process payments accurately and reliably while holding customer funds. Incorrect handling can cause duplicate charges, negative wallet balances, money being held indefinitely, or a customer being charged when the biller did not receive the payment. The system must therefore enforce payment limits, use a ledger for every money movement, handle timeouts and asynchronous callbacks, prevent duplicate processing, notify customers, and reconcile PayLink records against biller settlement files.

PayLink earns service fees and may pay agents a commission. Administrators must be able to maintain billers, services, fees, and limits. Support staff need traceability to investigate payments and manage eligible refunds. The backend must be modular so that new billers and future biller API changes can be introduced without changing unrelated business modules.

### 1.1 Project Goals

- Enable customers and agents to initiate bill payments through PayLink.
- Maintain accurate wallet balances using an auditable ledger.
- Prevent duplicate charges and negative balances.
- Integrate with at least three mock billers with different protocols: ElectroCo, AquaCo, and TopUpNet.
- Handle biller errors, timeouts, asynchronous callbacks, and reconciliation.
- Apply configurable fees, commissions, verification levels, and payment limits.
- Provide traceability through notifications, payment history, audit logs, and reports.
- Keep biller-specific communication isolated behind integration adapters.

### 1.2 In Scope

- Customer registration and verification levels.
- Wallet balance, top-ups, ledger entries, and transaction history.
- Biller and service catalog management.
- Bill inquiry and bill payment.
- Payment state management, idempotency, holds, releases, timeout handling, retries, and callbacks.
- ElectroCo, AquaCo, and TopUpNet integrations. NetCo batch integration is optional.
- Service fee and agent commission calculation.
- Payment limits and velocity checks.
- Support payment search and account blocking.
- SMS and push payment notifications; notification retry behavior.
- Administrative fee/limit configuration and audit logging.
- Daily settlement reconciliation and reporting.
- Refund requests for completed payments, subject to support approval and biller confirmation.
- Daily administrative statistics.

### 1.3 Out of Scope / Constraints

- Real card processing is not required; card top-up is simulated.
- The billers are mock services supplied or implemented for the project.
- A production-grade customer mobile application is not required; a simple web page or CLI is sufficient.
- NetCo's daily batch CSV integration is optional.
- The assignment requires a modular backend, not a production deployment to a public cloud in Phase 1.
- The technical stack is to be selected and documented by the team; the assignment allows Java Spring Boot, .NET, Node/NestJS, or Python/FastAPI.

---

## 2. Stakeholders

| Stakeholder | Interest / responsibility | Key needs |
|---|---|---|
| Customers | Use PayLink to fund wallets, inquire about bills, pay bills, view history, and request eligible refunds | Correct balances, clear fees, reliable payment outcomes, privacy, timely notifications |
| Agents | Accept cash/top-ups and initiate bill payments for customers | Accurate agent-assisted payments, commission calculation, agent wallet records, clear results |
| PayLink administrators | Configure billers, services, fees, limits, and view operational statistics | Secure administration, configurable rules, audit trail, accurate reports |
| Customer support employees | Investigate payment issues, search payment histories, block/unblock accounts, review refund requests | Complete payment history, clear failure reasons, role-based permissions, traceable actions |
| Billers (ElectroCo, AquaCo, TopUpNet; optionally NetCo) | Receive inquiries/payment requests and return results or settlement data | Correct protocol/format, valid references, reliable callbacks, consistent settlement records |
| PayLink management / business owner | Own business outcomes, customer trust, revenue, and operational risk | Correct money handling, service-fee revenue, agent commissions, extensibility, measurable quality |
| Engineering / QA team | Build, test, deploy, and maintain the backend | Testable requirements, stable interfaces, modularity, observable failure handling |
| Course instructor / teaching assistants | Assess compliance with the year-work brief | Traceability to required stories, acceptance criteria, NFR measurements, and documented decisions |
| External identity verification provider | Verify submitted customer identity information | Valid requests, secure handling, clear success/failure responses |
| Notification providers | Deliver SMS, push, and (where used) email messages | Valid destinations and payloads, retry-safe delivery, delivery status |

---

## 3. Definitions and Domain Rules

| Term | Definition |
|---|---|
| Biller | External company that issues a bill and receives payment |
| Bill inquiry | Request to a biller to retrieve the amount owed before payment |
| Wallet | Customer or agent money account with available and held balances |
| Ledger | Append-only record of money movements; balances are derived from ledger entries |
| Hold | Reservation of wallet funds while the biller's payment result is pending |
| Service fee | Amount charged by PayLink for a bill payment |
| Commission | Amount credited to an agent for an eligible completed agent-assisted payment |
| Idempotency key | Unique request key used to ensure a retried request does not create a second payment |
| Settlement file | Biller-provided list of payments received during a settlement period |
| Reconciliation | Comparison of PayLink payment records with biller settlement records |
| Unknown payment | Payment for which the biller response was not received before the timeout and the final outcome is not yet known |

### 3.1 Biller Integration Context

| Biller | Service | Interface | Required behavior |
|---|---|---|---|
| ElectroCo | Electricity | REST / JSON | Fast response; inquiry by meter number; payment normally confirmed immediately |
| AquaCo | Water | SOAP-style XML over HTTP | Slower response; different field names and error codes; may reject payment above bill amount |
| TopUpNet | Mobile top-up | REST / JSON with asynchronous callback | Initial accepted response followed minutes later by success/failed callback |
| NetCo (optional) | Internet | Daily batch CSV | PayLink uploads daily payment file and receives a result file the next morning |

### 3.2 Payment State Lifecycle

Every payment must be in exactly one state. Only the transitions below are valid:

| Current state | Event / condition | Next state |
|---|---|---|
| Initiated | Fraud checks pass and wallet has sufficient available funds | FundsHeld |
| Initiated | Fraud check fails or funds are insufficient | Rejected |
| FundsHeld | Request is sent to the biller | SentToBiller |
| SentToBiller | Biller confirms payment | Completed |
| SentToBiller | Biller refuses payment | Failed |
| SentToBiller | No answer within the timeout | Unknown |
| Unknown | Biller later confirms through callback, retry, or settlement file | Completed |
| Unknown | Biller later refuses or reconciliation confirms no payment | Failed |
| Failed | Held funds are released to the wallet | Refunded |

`Completed`, `Rejected`, and `Refunded` are final states. An `Unknown` payment must not be refunded automatically because the biller may already have received the money. A refund of a completed payment is a separate business process described in FR-27.

### 3.3 Fixed Business Rules

These values are defined by the project brief and should be stored as configuration rather than hard-coded.

| Rule | Value |
|---|---|
| Basic customer daily payment limit | 5,000 EGP |
| Verified customer daily payment limit | 30,000 EGP |
| Minimum single payment | 5 EGP |
| Maximum single payment | 10,000 EGP |
| Electricity fee | Fixed 2.50 EGP |
| Water fee | Fixed 2.50 EGP |
| Mobile top-up fee | 1.5% of payment amount, with a minimum fee of 1 EGP and no maximum fee specified by the project brief; round the calculated fee to two decimal places. |
| Internet fee | 2 EGP for bills up to and including 200 EGP; 4 EGP above 200 EGP |
| Promotion | Fee is 0 for one configured biller during configured start/end dates |
| Agent commission | 40% of service fee, credited to agent wallet only when payment completes |
| Velocity rule | More than 5 payment attempts in a rolling 60-second window from one account triggers a 10-minute block; all attempts count, including rejected or failed attempts. |
| Live biller timeout | 10 seconds; payment becomes `Unknown` |
| Unknown payment retries | Up to 3 re-queries after 1, 5, and 15 minutes; then wait for reconciliation |
| Notification retries | Retry a failed SMS or email up to 3 additional times after the initial attempt, then mark `Undelivered` |
| Monetary precision | Use exact decimal types; never floating-point types for money |

### 3.4 Ambiguities and Decisions

The following items required interpretation because the project brief did not define every implementation detail. The decisions below were approved by the project team and are treated as the requirements baseline. They clarify implementation behavior without adding unsupported business features.

| Requirement | Ambiguity / point requiring clarification | Team decision | Reason |
|---|---|---|---|
| FR-2 — Customer verification upgrade | The brief requires an external National ID verification service but does not define additional identity-checking steps or provider-specific behavior. | PayLink sends the customer's required National ID information to the configured external verification provider and upgrades the verification level only after receiving a successful confirmation. A rejection or unavailable provider leaves the existing level unchanged. No additional verification steps are assumed. | Keeps the workflow within the stated external-verification requirement and avoids inventing extra checks. |
| FR-18 — Daily payment limits | The brief defines the daily limits but does not fully specify which payment amounts and dates contribute to the daily total. | Count only completed bill principal amounts. Use the payment's completion date in Egypt local time. Exclude service fees, and do not count pending, Unknown, rejected, or failed payments. | Provides a consistent, testable calculation and ensures fees do not consume the bill-payment limit. |
| FR-19 — Payment velocity blocking | The brief's threshold needs a precise window, attempt-counting rule, and blocking duration. | Use a rolling 60-second window. Count every payment attempt, including attempts later rejected or failed. More than five attempts triggers a 10-minute account block. | Makes the velocity rule deterministic and prevents repeated unsuccessful attempts from bypassing the limit. |
| FR-23 — Notification retries | The notification channels covered by retry behavior need to be consistent with the fixed business rule. | Retry failed SMS and email notifications up to three additional times after the initial attempt. Push notifications are not included in this retry requirement. After the retries are exhausted, mark the notification `Undelivered`. | Aligns FR-23 with the notification retry rule and avoids extending retry behavior to an unrequested channel. |

---

## 4. Functional Requirements and User Stories

**Priority definitions:**  
- **Must:** Essential for the minimum viable system or explicitly mandatory in the project brief.  
- **Should:** Important and expected, but can be delivered after Must requirements if time is constrained.  
- **Could:** Desirable enhancement that may be deferred without preventing the core system from working.

The 28 stories below retain the functional requirement identifiers (FR-1 to FR-28) and priorities from the project brief. Each story has Given/When/Then acceptance criteria.

### 4.1 Accounts and Wallet

### FR-1 — Customer Registration
**Priority: Must**

As a customer, I want to create an account using my phone number and password, so that I can securely access PayLink.

**Acceptance Criteria**

- **Given** a visitor enters a valid, unused phone number and a password that meets the security rules, **when** they submit the registration form, **then** PayLink creates an account with a basic verification level and sends an OTP to the phone number.
- **Given** a customer enters the correct OTP, **when** PayLink verifies it, **then** the phone number is marked as verified.
- **Given** a visitor enters a phone number that is already registered, **when** they submit registration, **then** PayLink rejects the registration and displays an appropriate message.
- **Given** a customer enters an incorrect or expired OTP, **when** they attempt verification, **then** PayLink rejects the OTP and allows another attempt according to the configured limits.

### FR-2 — Upgrade Customer Verification
**Priority: Should**

As a customer, I want to upgrade my verification level through an external National ID verification service, so that I can access higher wallet and payment limits.

**Acceptance Criteria**

- **Given** a customer has a basic verification level, **when** they submit the required National ID information, **then** PayLink sends the information to the configured external verification service.
- **Given** the external service confirms the customer's identity, **when** PayLink receives the successful response, **then** the customer's verification level is upgraded.
- **Given** the external service rejects the submitted information, **when** PayLink receives the rejection, **then** the customer's verification level remains unchanged and the customer is informed.
- **Given** the external service is unavailable or times out, **when** a verification request is submitted, **then** PayLink does not upgrade the account and informs the customer that verification could not be completed.

### FR-3 — View Wallet Balance and Transaction History
**Priority: Must**

As a customer, I want to view my available balance, held balance, and transaction history, so that I can track my money.

**Acceptance Criteria**

- **Given** a customer is logged in, **when** they open their wallet, **then** PayLink displays their available balance and held balance.
- **Given** a customer has previous wallet transactions, **when** they open their transaction history, **then** PayLink displays their transactions and relevant details.
- **Given** a customer has no previous transactions, **when** they open their history, **then** PayLink displays an appropriate empty-state message.
- **Given** a customer requests wallet information, **when** PayLink retrieves it, **then** it displays only information belonging to that customer.

### FR-4 — Wallet Top-Up
**Priority: Must**

As a customer, I want to add money to my wallet using a simulated card payment or agent cash, so that I can pay bills through PayLink.

**Acceptance Criteria**

- **Given** a customer chooses the simulated card top-up option and enters a valid amount, **when** the simulated payment succeeds, **then** PayLink credits the customer's wallet.
- **Given** a customer receives cash through an agent, **when** the agent completes a valid top-up operation, **then** PayLink credits the customer's wallet.
- **Given** a top-up operation fails, **when** PayLink processes the result, **then** the customer's wallet is not credited.
- **Given** a top-up succeeds, **when** the wallet is updated, **then** PayLink records the balance movement in the ledger.

### FR-5 — Ledger Entries
**Priority: Must**

As the PayLink system, I want every wallet balance change to create a ledger entry, so that balances can be calculated accurately and all money movements can be tracked.

**Acceptance Criteria**

- **Given** money is added to or removed from a wallet, **when** the operation succeeds, **then** PayLink creates a corresponding ledger entry.
- **Given** a wallet has multiple ledger entries, **when** PayLink calculates its balance, **then** the balance is computed from the ledger entries.
- **Given** a payment places money on hold, **when** the hold is created, **then** PayLink records the movement between available and held funds.
- **Given** a payment is refunded, **when** the refund is completed, **then** PayLink records the returned amount as a ledger entry.
- **Given** a ledger entry has been created, **when** another transaction occurs, **then** the existing ledger entry is not silently overwritten.

---

### 4.2 Biller Catalog

### FR-6 — Manage Billers and Services
**Priority: Must**

As an administrator, I want to add, edit, and disable billers and their services, so that PayLink can manage the companies and services available to customers.

**Acceptance Criteria**

- **Given** an administrator has the required permissions, **when** they add a biller with valid information, **then** PayLink saves the biller.
- **Given** an existing biller or service is available, **when** an authorized administrator edits its information, **then** PayLink saves the updated information.
- **Given** an administrator disables a biller or service, **when** the change is saved, **then** customers can no longer use that disabled biller or service.
- **Given** a user does not have the required administrative permission, **when** they attempt to manage a biller, **then** PayLink rejects the operation.

### FR-7 — View Available Billers and Required Fields
**Priority: Must**

As a customer, I want to view available billers and the information required by each service, so that I know what details to provide before making a payment.

**Acceptance Criteria**

- **Given** a customer opens the biller list, **when** PayLink retrieves available billers, **then** it displays the active billers and their services.
- **Given** a customer selects a service, **when** PayLink displays its details, **then** it shows the required input fields, such as a meter number or phone number.
- **Given** a biller or service is disabled, **when** a customer views the available list, **then** the disabled service is not offered for payment.

---

### 4.3 Payment Processing and Biller Integration

### FR-8 — Bill Inquiry
**Priority: Must**

As a customer, I want to inquire about a bill before paying it, so that I know the amount due and the total amount PayLink will charge me.

**Acceptance Criteria**

- **Given** a customer selects a biller and enters valid required information, **when** they request a bill inquiry, **then** PayLink sends an inquiry to the selected biller.
- **Given** the biller returns a valid bill amount, **when** PayLink receives the response, **then** it displays the bill amount, applicable service fee, and total amount.
- **Given** the biller returns an error or the bill information is invalid, **when** PayLink receives the response, **then** it informs the customer and does not start a payment.
- **Given** the bill inquiry is successful, **when** the customer reviews the result, **then** they can decide whether to proceed with payment.

### FR-9 — Pay a Bill
**Priority: Must**

As a customer, I want to pay a bill using my PayLink wallet, so that I can complete bill payments without visiting the biller's office.

**Acceptance Criteria**

- **Given** a customer has a valid bill inquiry and sufficient available funds, **when** they confirm payment, **then** PayLink starts the payment process.
- **Given** the payment passes the required checks and the biller confirms it, **when** PayLink receives confirmation, **then** the payment is marked as Completed.
- **Given** the biller refuses the payment, **when** PayLink receives the refusal, **then** the payment is marked as Failed and the held funds are released.
- **Given** the payment is successful, **when** PayLink completes processing, **then** it records the relevant money movements and generates a payment reference.

### FR-10 — Idempotent Payment Requests
**Priority: Must**

As a customer, I want repeated payment requests with the same idempotency key to return the original result, so that network retries do not charge me more than once.

**Acceptance Criteria**

- **Given** a payment request has been processed with an idempotency key, **when** the same request is submitted again with the same key, **then** PayLink returns the original result without creating another payment.
- **Given** a payment request is repeated because of a slow network, **when** PayLink receives the repeated request, **then** the customer is charged only once.
- **Given** a request uses a different idempotency key, **when** PayLink receives it, **then** it is handled as a separate request subject to the normal payment rules.

### FR-11 — Payment Life Cycle
**Priority: Must**

As the PayLink system, I want every payment to follow the defined payment life cycle, so that payment status changes remain controlled and consistent.

**Acceptance Criteria**

- **Given** a payment is Initiated and fraud checks pass with sufficient wallet funds, **when** the system processes it, **then** its state changes to FundsHeld.
- **Given** a payment is Initiated and fraud checks fail or funds are insufficient, **when** the system processes it, **then** its state changes to Rejected.
- **Given** a payment is FundsHeld, **when** the request is sent to the biller, **then** its state changes to SentToBiller.
- **Given** a payment is SentToBiller, **when** the biller confirms it, **then** its state changes to Completed.
- **Given** a payment is SentToBiller, **when** the biller refuses it, **then** its state changes to Failed.
- **Given** a payment is SentToBiller, **when** no response is received within the timeout, **then** its state changes to Unknown.
- **Given** a payment is Unknown, **when** the biller later confirms it through a callback, retry, or settlement file, **then** its state changes to Completed.
- **Given** a payment is Unknown, **when** the biller later refuses it or reconciliation confirms that no payment occurred, **then** its state changes to Failed.
- **Given** a payment is Failed, **when** the held funds are released to the wallet, **then** its state changes to Refunded.
- **Given** a payment is Completed, Rejected, or Refunded, **when** another state transition is attempted, **then** PayLink rejects the invalid transition.
- **Given** a payment is Unknown, **when** its result is still uncertain, **then** PayLink does not automatically refund it.

### FR-12 — Hold and Release Funds
**Priority: Must**

As the PayLink system, I want to hold wallet funds before calling a biller and release them if the payment fails, so that customers are not charged incorrectly.

**Acceptance Criteria**

- **Given** a payment passes the required checks and the wallet has sufficient available funds, **when** payment processing begins, **then** PayLink moves the required amount from available funds to held funds.
- **Given** funds have been held for a payment, **when** the payment is sent to the biller, **then** the held funds remain reserved until the result is known.
- **Given** the biller refuses the payment, **when** PayLink marks it as Failed, **then** the held funds are released to the customer's available balance.
- **Given** the payment result is Unknown, **when** PayLink is still waiting for confirmation, **then** the held funds remain reserved.
- **Given** a payment is confirmed as Completed, **when** PayLink finalizes it, **then** the held funds are treated as a completed charge rather than released.

### FR-13 — Handle Biller Timeouts and Re-Queries
**Priority: Must**

As the PayLink system, I want to handle biller timeouts and re-query payments with unknown results, so that payment outcomes can be determined without charging customers incorrectly.

**Acceptance Criteria**

- **Given** a live biller does not respond within 10 seconds, **when** the timeout occurs, **then** PayLink changes the payment state to Unknown.
- **Given** a payment becomes Unknown, **when** PayLink informs the customer, **then** the customer is told that the payment is still being processed.
- **Given** a payment is Unknown, **when** the retry schedule starts, **then** PayLink re-queries after 1 minute, 5 minutes, and 15 minutes, up to three times.
- **Given** a re-query confirms that the biller received the payment, **when** PayLink receives the confirmation, **then** the payment becomes Completed.
- **Given** a re-query confirms that the biller did not receive the payment, **when** PayLink receives the result, **then** the payment becomes Failed and the held funds are released.
- **Given** the payment remains Unknown after the three retries, **when** the retry process ends, **then** PayLink leaves it waiting for reconciliation.

### FR-14 — Handle Asynchronous Biller Callbacks
**Priority: Must**

As the PayLink system, I want to receive asynchronous callbacks from TopUpNet and ignore duplicate callbacks, so that delayed payment results are processed correctly.

**Acceptance Criteria**

- **Given** a TopUpNet payment has been accepted for processing, **when** TopUpNet sends a success callback, **then** PayLink updates the payment to Completed.
- **Given** a TopUpNet payment has been accepted for processing, **when** TopUpNet sends a failed callback, **then** PayLink updates the payment to Failed and releases the held funds.
- **Given** PayLink has already processed a callback, **when** the same callback is received again, **then** PayLink ignores the duplicate and does not repeat the financial operation.
- **Given** a duplicate callback is received, **when** PayLink ignores it, **then** the duplicate event is logged.
- **Given** TopUpNet sends a callback, **when** PayLink receives it, **then** PayLink authenticates the callback and validates its unique callback/event ID and original PayLink payment reference before processing it.
- **Given** a callback has an invalid authentication result, unknown event ID, or unmatched PayLink payment reference, **when** PayLink validates it, **then** PayLink rejects it without changing the payment or wallet.

### FR-15 — Support Multiple Billers
**Priority: Must**

As the PayLink system, I want to support at least three billers with different communication formats, so that customers can pay different types of bills through one platform.

**Acceptance Criteria**

- **Given** the system is configured with ElectroCo, AquaCo, and TopUpNet, **when** customers use their services, **then** PayLink can communicate with all three billers.
- **Given** ElectroCo uses REST and JSON, **when** PayLink sends an inquiry or payment request, **then** the ElectroCo integration handles its required format.
- **Given** AquaCo uses SOAP-style XML over HTTP, **when** PayLink sends an inquiry or payment request, **then** the AquaCo integration handles its required format and error responses.
- **Given** TopUpNet uses REST and JSON with asynchronous callbacks, **when** PayLink sends a top-up request, **then** the TopUpNet integration handles the initial response and later callback.
- **Given** a new biller needs to be added, **when** its integration and configuration are introduced, **then** existing modules remain unchanged.

---

### 4.4 Fees and Commissions

### FR-16 — Calculate Service Fees
**Priority: Must**

As the PayLink system, I want to calculate service fees according to the defined business rules, so that customers are charged the correct total amount.

**Acceptance Criteria**

- **Given** a customer pays an electricity or water bill, **when** PayLink calculates the service fee, **then** it applies a fixed fee of 2.50 EGP.
- **Given** a customer makes a mobile top-up, **when** PayLink calculates the service fee, **then** it applies 1.5% of the payment amount with a minimum fee of 1 EGP and no maximum fee specified by the project brief.
- **Given** a customer pays an internet bill of 200 EGP or less, **when** PayLink calculates the service fee, **then** it applies a fee of 2 EGP.
- **Given** a customer pays an internet bill above 200 EGP, **when** PayLink calculates the service fee, **then** it applies a fee of 4 EGP.
- **Given** a promotion is active for a configured biller, **when** a customer pays that biller during the promotion period, **then** the service fee is zero.
- **Given** a promotion period has ended or does not apply to the selected biller, **when** PayLink calculates the fee, **then** it applies the normal fee rule.
- **Given** PayLink calculates a percentage-based fee or commission, **when** the result has more than two decimal places, **then** PayLink rounds it to two decimal places.
- **Given** PayLink calculates any monetary amount, **when** it performs calculations and rounding, **then** it uses exact decimal types rather than floating-point types.
- **Given** PayLink calculates a mobile top-up fee, **when** 1.5% of the payment amount is less than 1 EGP, **then** PayLink applies the 1 EGP minimum fee.

### FR-17 — Agent Payments and Commission
**Priority: Should**

As an agent, I want to pay bills on behalf of customers and earn commission, so that customers can use PayLink through agent locations.

**Acceptance Criteria**

- **Given** an agent is authorized to perform payments, **when** they submit a valid payment request on behalf of a customer, **then** PayLink processes the payment using the normal payment rules.
- **Given** an agent-assisted payment is completed successfully, **when** PayLink calculates the commission, **then** it credits the agent with 40% of the service fee, rounded to two decimal places.
- **Given** an agent-assisted payment fails, **when** PayLink processes the failure, **then** no commission is credited.
- **Given** an agent receives commission, **when** the commission is credited, **then** PayLink records the movement in the ledger.

---

### 4.5 Fraud Checks and Payment Limits

### FR-18 — Enforce Payment Limits
**Priority: Must**

As the PayLink system, I want to enforce single-payment and daily payment limits, so that customers cannot exceed the allowed payment amounts.

**Acceptance Criteria**

- **Given** a customer has a basic verification level, **when** their daily total of completed bill principal amounts would exceed 5,000 EGP, **then** PayLink rejects the payment and displays a clear reason.
- **Given** a customer has a verified level, **when** their daily total of completed bill principal amounts would exceed 30,000 EGP, **then** PayLink rejects the payment and displays a clear reason.
- **Given** a customer attempts a payment below 5 EGP or above 10,000 EGP, **when** PayLink validates the amount, **then** it rejects the payment.
- **Given** a payment is pending, Unknown, rejected, or failed, **when** PayLink calculates the daily limit total, **then** that payment is not counted. A payment is counted only when it reaches Completed, using its completion date in Egypt local time.
- **Given** a payment has a promotional fee of zero, **when** PayLink calculates the daily limit total, **then** the bill principal amount still counts; service fees are excluded from the daily limit.
- **Given** the Egypt-local calendar day reaches midnight, **when** PayLink calculates the daily limit, **then** the daily total starts a new day.
- **Given** a customer's payment is within the applicable limits, **when** the other required checks pass, **then** PayLink allows the payment to continue.
- **Given** multiple payment requests arrive at the same time and the wallet balance only covers one, **when** PayLink processes them, **then** only one can succeed and the balance never becomes negative.

### FR-19 — Payment Velocity Blocking
**Priority: Should**

As the PayLink system, I want to block an account temporarily when it makes more than five payments within 60 seconds, so that suspicious payment activity can be limited.

**Acceptance Criteria**

- **Given** an account makes five or fewer payments within 60 seconds, **when** PayLink checks its payment activity, **then** this velocity rule does not block the account.
- **Given** an account makes more than five payment attempts within a rolling 60-second window, **when** PayLink detects the activity, **then** it blocks the account for 10 minutes. All attempts count, including attempts that are later rejected or fail.
- **Given** an account is blocked by the velocity rule, **when** it attempts another payment during the blocking period, **then** PayLink rejects the payment.
- **Given** the 10-minute blocking period has ended, **when** the customer attempts a payment, **then** PayLink allows the request to proceed through the normal checks.

---

### 4.6 Support and Account Management

### FR-20 — Search and View Payment History
**Priority: Must**

As a support employee, I want to search for a payment and view its full history, so that I can investigate customer questions and payment problems.

**Acceptance Criteria**

- **Given** a support employee has the required payment-search permission, **when** they search using a payment reference, **then** PayLink displays the matching payment.
- **Given** a payment is found, **when** the employee opens its details, **then** PayLink displays its date and time, customer reference, biller, service, amount, fees, current status, and payment history.
- **Given** a payment has failed, **when** the employee views its details, **then** PayLink displays the available failure reason.
- **Given** an employee does not have permission to view payment details, **when** they attempt to access them, **then** PayLink denies access and records the unauthorized attempt.
- **Given** no payment matches the search reference, **when** the employee submits the search, **then** PayLink displays a clear no-results message.

### FR-21 — Block and Unblock Customer Accounts
**Priority: Should**

As an authorized staff member, I want to block or unblock customer accounts according to my assigned role permissions, so that account restrictions are handled securely.

**Acceptance Criteria**

- **Given** a staff member has the account-blocking permission, **when** they block a customer account and provide a reason, **then** PayLink blocks the account and records the action.
- **Given** a staff member has the account-unblocking permission, **when** they unblock a customer account, **then** PayLink restores the account's permitted access and records the action.
- **Given** a staff member does not have the required permission, **when** they attempt to block or unblock an account, **then** PayLink rejects the action.
- **Given** an account is blocked, **when** the customer attempts a restricted operation, **then** PayLink rejects the operation and provides an appropriate message.
- **Given** an account is blocked or unblocked, **when** the action is completed, **then** the audit log records who performed it, when it happened, and the reason.

---

### 4.7 Notifications

### FR-22 — Customer Payment Notifications
**Priority: Must**

As a customer, I want to receive SMS and push notifications when a payment succeeds or fails, so that I know the result of my transaction.

**Acceptance Criteria**

- **Given** a payment is completed successfully, **when** PayLink processes the final result, **then** it sends the customer an SMS and a push notification.
- **Given** a payment fails, **when** PayLink processes the final result, **then** it sends the customer an SMS and a push notification explaining the failure.
- **Given** a payment becomes Unknown, **when** PayLink informs the customer, **then** it communicates that the payment is still being processed rather than reporting it as completed or failed.
- **Given** a notification is sent, **when** the message is generated, **then** it contains relevant payment information and does not expose sensitive information unnecessarily.

### FR-23 — Retry Failed Notifications
**Priority: Should**

As the PayLink system, I want to retry failed notifications up to three times, so that customers have a better chance of receiving important payment updates.

**Acceptance Criteria**

- **Given** an SMS or email notification fails, **when** PayLink detects the failure, **then** it makes up to three additional retry attempts after the initial attempt.
- **Given** an SMS or email notification continues to fail, **when** three additional retry attempts after the initial attempt have been made, **then** PayLink marks it as Undelivered.
- **Given** a notification provider is unavailable, **when** a payment is completed, **then** the payment remains completed even if the notification cannot be delivered.
- **Given** a notification is marked as Undelivered, **when** PayLink records the result, **then** the notification status is available for monitoring.

---

### 4.8 Configuration and Audit

### FR-24 — Edit Fees and Limits
**Priority: Should**

As an authorized administrator, I want to edit fee and limit values without redeploying the system, so that PayLink's business rules can be updated efficiently.

**Acceptance Criteria**

- **Given** an administrator has the required configuration-management permission, **when** they submit valid new fee or limit values, **then** PayLink saves the changes without requiring a system redeployment or customer app update.
- **Given** a user does not have the required permission, **when** they attempt to change fees or limits, **then** PayLink rejects the change.
- **Given** the effective time of a valid change has arrived, **when** a new payment is processed, **then** PayLink applies the updated configuration.
- **Given** a fee or limit value is changed, **when** the change is saved, **then** the audit log records the administrator, timestamp, previous value, new value, and reason.
- **Given** an invalid configuration value is submitted, **when** the administrator saves it, **then** PayLink rejects it and explains the validation error.

### FR-25 — Audit Logging
**Priority: Must**

As the PayLink system, I want every money movement and administrative action to be written to an audit log, so that important activities can be traced and reviewed.

**Acceptance Criteria**

- **Given** a money movement occurs, **when** PayLink completes the operation, **then** it creates an audit record containing who or what initiated it, when it happened, and why.
- **Given** an administrator performs an action, **when** the action is completed, **then** PayLink records the administrator, action, timestamp, and relevant details.
- **Given** an account is blocked or unblocked, **when** the action occurs, **then** PayLink records who performed it and the reason.
- **Given** an administrator changes fees or limits, **when** the change is saved, **then** PayLink records the old and new values.
- **Given** an audit record has been created, **when** users access normal application functions, **then** they cannot silently modify or delete that record.

---

### 4.9 Reconciliation and Refunds

### FR-26 — Daily Reconciliation Report
**Priority: Should**

As a support employee, I want PayLink to produce a daily reconciliation report from a biller's settlement file, so that differences between PayLink records and biller records can be identified.

**Acceptance Criteria**

- **Given** PayLink receives a valid settlement CSV, **when** the reconciliation process runs, **then** it compares the biller's payment records with PayLink's payment records using the unique payment reference, amount, payment status, transaction date/time, and biller reference.
- **Given** the daily reconciliation schedule is reached, **when** the settlement data is available, **then** PayLink runs reconciliation nightly; when a result file is received, PayLink processes it.
- **Given** a payment appears in the settlement file but PayLink has a different status, **when** reconciliation detects the difference, **then** it flags the payment in the report.
- **Given** a payment is recorded as Failed by PayLink but appears in the biller's settlement file, **when** reconciliation detects the mismatch, **then** it flags the difference for support review.
- **Given** reconciliation finishes, **when** the report is generated, **then** authorized staff can view the identified differences.
- **Given** a settlement file is invalid or cannot be processed, **when** reconciliation attempts to read it, **then** PayLink reports the processing problem.

### FR-27 — Request a Refund for a Completed Payment
**Priority: Could**

As a customer, I want to request a refund for a completed payment, so that I can recover money when a refund is permitted by the biller.

**Acceptance Criteria**

- **Given** a customer has a completed payment, **when** they submit a refund request with a reason, **then** PayLink records the request and sends it for support review.
- **Given** the payment is not eligible for a refund under the applicable biller's refund policy, **when** a refund is requested, **then** PayLink rejects the request and explains why.
- **Given** a refund request is eligible, **when** support reviews it, **then** an authorized support employee can approve or reject the request.
- **Given** support approves an eligible refund request, **when** the refund process starts, **then** PayLink sends the refund request to the biller and marks the refund as pending biller confirmation.
- **Given** the biller confirms the refund, **when** PayLink receives and validates the confirmation, **then** PayLink credits the customer's wallet and records the credit as a ledger entry.
- **Given** the biller rejects the refund, **when** PayLink receives the rejection, **then** the customer's wallet is not credited and the refund request is marked as rejected with a reason.
- **Given** the biller has not yet confirmed the refund, **when** the customer checks the request, **then** PayLink displays that the refund is still pending.
- **Given** PayLink receives a duplicate refund confirmation, **when** it processes the duplicate, **then** the wallet is not credited a second time.
- **Given** the biller does not respond, **when** the refund request is still awaiting confirmation, **then** PayLink keeps it pending and does not credit the customer's wallet automatically.

---

### 4.10 Administrative Statistics

### FR-28 — View Daily Administrative Statistics
**Priority: Could**

As an administrator, I want to view daily totals for payments, fees earned, commissions paid, and failures per biller, so that I can monitor PayLink's daily performance.

**Acceptance Criteria**

- **Given** an administrator has the required reporting permission, **when** they open the daily statistics page, **then** PayLink displays the total number of payments for the selected day.
- **Given** payment fee records are available, **when** the daily report is generated, **then** PayLink displays the total fees earned.
- **Given** agent commission records are available, **when** the daily report is generated, **then** PayLink displays the total commissions paid.
- **Given** payment failures exist, **when** the daily report is generated, **then** PayLink displays the number of failures for each biller.
- **Given** a user does not have reporting permission, **when** they attempt to access the administrative statistics, **then** PayLink denies access.

---

### 4.11 Important Payment and Refund Distinction

PayLink handles failed payments and refunds of completed payments differently:

1. **Failed payment:** If the biller refuses the payment, PayLink marks it as Failed and releases the held funds to the customer's wallet. The payment then moves to Refunded, according to the assignment's payment life cycle.
2. **Unknown payment:** If the biller does not respond, PayLink keeps the funds held and follows the retry and reconciliation rules. It must not automatically refund an uncertain payment.
3. **Refund of a completed payment:** The customer requests a refund, support approves it, and PayLink waits for the biller's confirmation before crediting the customer's wallet.

This distinction prevents PayLink from returning money when the biller may already have received the original payment.

---

## 5. Non-Functional Requirements (NFRs)

The assignment requires at least six measurable NFRs. The following six are the expected quality attributes and targets stated in the project brief. These are system-level quality requirements, not additional user stories.

| ID | Quality attribute | Requirement / measurable target | Verification evidence |
|---|---|---|---|
| NFR-1 | Correctness | The system shall produce **zero duplicate charges and zero negative wallet balances** in the duplicate-request and concurrent-payment test scenarios. | Automated tests for repeated idempotency keys and two simultaneous payments competing for insufficient wallet funds; assert one charge at most and balance never below zero. |
| NFR-2 | Performance | The system shall sustain **100 payment requests per second for 1 minute** against the mock billers during the defined load test. | Load-test report showing throughput over the full 60-second interval, request count, and response/error statistics. |
| NFR-3 | Resilience | An outage or unavailability of one biller shall **not stop payment processing to other billers**. | Integration test: make one mock biller unavailable, then verify a payment to another healthy biller can still be processed. |
| NFR-4 | Modifiability | Adding a new biller shall require changes only to the **Biller Integration module and configuration**; existing business modules shall remain unchanged. | Change demonstration / code review showing the new adapter and configuration, with no changes to Accounts/Wallet, Payment Processing, Fees, or other existing modules. |
| NFR-5 | Auditability | **100% of money movements** shall have an audit record containing **who/what initiated the action, when it happened, and why**. | Automated test or audit reconciliation that compares money-movement records with audit records and confirms complete coverage and required fields. |
| NFR-6 | Testability | Domain logic shall achieve **at least 70% line coverage**, measured in the CI pipeline. | CI coverage report for the domain logic showing line coverage of 70% or higher. |

### 5.1 NFR Measurement Notes

- NFR-1 must be checked under both duplicate requests and concurrent requests, not only normal sequential payments.
- NFR-2 is tested in Docker on a team computer using mock billers at 100 payment requests per second for one minute. Record the computer CPU/RAM, software/runtime versions, mock-biller behavior, throughput, and failures so the result is reproducible.
- NFR-3 means biller failures are isolated. It does not mean payments to the unavailable biller must succeed.
- NFR-4 is verified by inspecting the actual files changed for a new-biller addition.
- NFR-5 applies to all money movements, including top-ups, holds/releases, completed charges, wallet credits, and agent commissions.
- NFR-6 is measured in CI, not estimated manually.

---
