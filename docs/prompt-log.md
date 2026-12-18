\# PayLink – AI Prompt Engineering Log



\*\*Project:\*\* PayLink Year Work Project  

\*\*Phase:\*\* Phase 1 – Requirements, Design and DevOps Foundation  

\*\*Author:\*\* Khaled  

\*\*Role:\*\* DevOps / Setup Lead  

\*\*AI Tool:\*\* ChatGPT – GPT-6.2  

\*\*Programming Language:\*\* Python 3.12  

\*\*Framework:\*\* FastAPI  

\*\*Repository:\*\* PayLink  

\*\*Individual Responsibilities:\*\* Development Environment, Docker, CI/CD, Testing and DevOps Documentation



\---



\# 1. Introduction



This document records the use of Generative AI during the implementation of the DevOps foundation of the PayLink project.



The objective is to demonstrate how AI was used as a development assistant, how its suggestions were evaluated, and how incomplete or incorrect responses were improved through structured prompts and iterative refinement.



The prompting approach focuses on:



\- Providing clear project context and technical requirements.

\- Defining specific tasks and expected results.

\- Supplying relevant inputs, errors and environment details.

\- Specifying technical constraints.

\- Critically evaluating AI-generated responses.

\- Refining prompts when initial answers are incomplete or incorrect.

\- Verifying generated solutions through actual execution and testing.



AI-generated responses were treated as suggestions rather than verified solutions. All important configurations and commands were checked against the actual development environment.



\*\*Note:\*\* The prompts in this document are reconstructed summaries of the recorded development interactions, not verbatim transcripts of every conversation.



\---



\# 2. Prompt Engineering Methodology



\## 2.1 Structured Prompt Components



The following five components were used when requesting technical assistance.



| Component | Description | Application in PayLink |

|---|---|---|

| Context / Role | Defines the model's role and project situation. | Act as a Python backend and DevOps engineer working on PayLink. |

| Task | Defines the exact action required. | Configure FastAPI, Docker, PostgreSQL or GitHub Actions. |

| Input | Provides relevant project information. | Python version, project files, PowerShell output and error messages. |

| Constraints | Defines technical restrictions and requirements. | Preserve existing files, use Python 3.12, FastAPI and PostgreSQL. |

| Expected Output | Defines the expected response format. | Configuration files, commands, explanations and verification steps. |



\## 2.2 Prompt Improvement Techniques



The following techniques were applied:



1\. \*\*Specificity:\*\* Providing exact technical information instead of general instructions.

2\. \*\*Output Formatting:\*\* Requesting commands, configuration files and structured explanations.

3\. \*\*Decomposition:\*\* Dividing complex tasks into smaller implementation steps.

4\. \*\*Iteration:\*\* Improving prompts when initial responses were incomplete.

5\. \*\*Assumption Checking:\*\* Identifying missing information and environment-specific assumptions.

6\. \*\*Verification:\*\* Testing AI-generated solutions before accepting them.



\---



\# 3. AI Prompt Log – Individual Entries



The following table records the main AI-assisted activities performed by Khaled.



| Date | Author | Stage | Tool and Model | Prompt | Summary of Answer | Verdict (Accepted, Fixed, Rejected) and Why |

|---|---|---|---|---|---|---|

| 2026-11-24 | Khaled | Environment Setup | ChatGPT – GPT-6.2 | Help me prepare a Python 3.12 environment for a FastAPI backend project on Windows PowerShell. Include dependencies and verification commands. | Provided virtual environment setup instructions and the required Python packages. | \*\*Accepted:\*\* Python 3.12, FastAPI, SQLAlchemy, Psycopg, Pytest and Ruff were installed and verified successfully. |

| 2026-11-24 | Khaled | Docker Configuration | ChatGPT – GPT-6.2 | Configure a Dockerfile and Docker Compose for a Python FastAPI application connected to PostgreSQL 16. | Generated Docker configuration and commands to build and start the application. | \*\*Fixed:\*\* The initial instructions did not account for Windows Notepad adding the `.txt` extension. The actual filename was inspected and corrected before building. |

| 2026-11-24 | Khaled | Docker Troubleshooting | ChatGPT – GPT-6.2 | Diagnose why Docker Desktop cannot connect to dockerDesktopLinuxEngine on Windows. Identify the underlying system dependency. | The initial troubleshooting did not identify the missing WSL installation. Further diagnostics revealed that WSL was not installed. | \*\*Fixed:\*\* The troubleshooting approach was refined to check WSL status and virtualization requirements. WSL 2 was installed and Docker Engine started successfully after restarting Windows. |

| 2026-11-24 | Khaled | CI/CD Implementation | ChatGPT – GPT-6.2 | Create a GitHub Actions workflow for Python 3.12 that installs dependencies, runs Ruff and Pytest, validates Docker Compose and builds the Docker image. | Generated a GitHub Actions workflow triggered by push, pull request and manual workflow dispatch events. | \*\*Accepted:\*\* The workflow was committed and pushed. GitHub Actions successfully executed the automated checks. |

| 2026-11-25 | Khaled | Clean Clone Testing | ChatGPT – GPT-6.2 | Explain how to verify that a fresh GitHub clone of PayLink can build and run independently using Docker Compose. Include API, database, test and lint checks. | Provided commands for cloning the repository, building containers and verifying the application. | \*\*Accepted:\*\* The clean clone built successfully. API and PostgreSQL containers started, PostgreSQL became healthy, two tests passed, Ruff passed and SELECT 1 returned successfully. |

| 2026-11-25 | Khaled | Requirements Review | ChatGPT – GPT-6.2 | Review the PayLink Requirements document against the project brief. Identify unsupported assumptions, inconsistencies and missing documentation. | Identified issues involving the mobile top-up fee, an unsupported 48-hour notification condition, and missing ambiguity documentation. | \*\*Fixed:\*\* The findings were communicated to the Requirements Lead. The revised document corrected the identified issues while retaining 28 functional requirements and six NFRs. |

| 2026-11-25 | Khaled | Documentation Review | ChatGPT – GPT-6.2 | Review the AI Prompt Log against the assignment requirements. Identify missing evidence of prompt refinement and verification. | Recommended a structured log containing initial prompts, AI responses, critique, improved prompts and verification evidence. | \*\*Fixed:\*\* The documentation structure was revised to include detailed prompt improvement cases and actual verification results. |



\---



\# 4. Detailed Prompt Improvement Cases



This section documents two important troubleshooting situations in which the initial AI guidance was incomplete and required refinement.



\## Case Study 1 – Dockerfile Creation on Windows



\*\*Stage:\*\* Docker Configuration



\*\*Date:\*\* 2026-11-24



\### 4.1 Initial Prompt



Help me create a Dockerfile for my FastAPI project and configure Docker Compose to run the application and PostgreSQL database.



\### 4.2 Initial AI Response



The initial instructions suggested creating the Dockerfile using Windows Notepad.



However, the actual file created by Windows was:



```text

Dockerfile.txt

```



Docker Compose expected:



```text

Dockerfile

```



The Docker build consequently failed with:



```text

failed to read dockerfile:

open Dockerfile: no such file or directory

```



\### 4.3 Critique of the Initial Response



| Evaluation | Finding |

|---|---|

| Correctness | The Docker configuration was usable, but the actual filename did not match the expected filename. |

| Completeness | Windows filename extensions were not considered. |

| Consistency | Docker Compose expected a different filename from the one created. |

| Simplicity | The solution was simple but lacked an additional file verification step. |

| Testability | The filename could have been checked before running the Docker build. |



\### 4.4 Improved Prompt



\*\*Context / Role:\*\*



You are assisting with Docker configuration for a Python 3.12 FastAPI project running on Windows PowerShell.



\*\*Task:\*\*



Diagnose and resolve a Docker build failure caused by a missing Dockerfile.



\*\*Input:\*\*



The project contains a file named `Dockerfile.txt` instead of `Dockerfile`.



\*\*Constraints:\*\*



\- Do not modify the application code.

\- Do not recreate or overwrite existing configuration files unnecessarily.

\- Account for Windows file extension behavior.

\- Preserve the existing Docker Compose configuration.



\*\*Expected Output:\*\*



1\. Explain the cause of the error.

2\. Provide safe PowerShell commands to inspect and correct the filename.

3\. Provide verification commands.

4\. Explain how to retry the Docker build.



\### 4.5 Improved Solution



The actual filename was inspected and renamed correctly.



Verification:



```powershell

Get-ChildItem -Force

Test-Path .\\Dockerfile

```



The Docker build was then executed:



```powershell

docker compose up --build -d

```



\### 4.6 Verification Results



\- Docker successfully located the Dockerfile.

\- The application image was built.

\- The Docker Compose configuration worked.

\- The API and PostgreSQL services started successfully.



\*\*Observed Improvement:\*\*



The refined approach included filesystem inspection and Windows-specific filename handling instead of assuming that Notepad had created the correct file.



\*\*Final Verdict: FIXED\*\*



\---



\## Case Study 2 – Docker Engine and WSL Troubleshooting



\*\*Stage:\*\* Environment Troubleshooting



\*\*Date:\*\* 2026-11-24



\### 4.7 Initial Prompt



Docker Desktop cannot connect to the Docker API on Windows. Help me identify the cause and resolve the issue.



\### 4.8 Initial AI Response



The initial troubleshooting focused on Docker Desktop and engine availability.



However, this did not identify the underlying system dependency.



Additional investigation showed:



```text

The Windows Subsystem for Linux is not installed.

```



The machine had virtualization enabled, but WSL was missing.



\### 4.9 Critique of the Initial Response



| Evaluation | Finding |

|---|---|

| Correctness | The initial troubleshooting did not identify the missing WSL dependency. |

| Completeness | WSL status and Windows optional components needed to be checked. |

| Consistency | Docker Desktop required a Linux engine, but its supporting environment was not installed. |

| Simplicity | System diagnostics were needed before attempting additional Docker configuration changes. |

| Testability | WSL status and Docker server availability could be checked through commands. |



\### 4.10 Improved Prompt



\*\*Context / Role:\*\*



Act as a Windows and Docker troubleshooting engineer.



\*\*Task:\*\*



Identify why Docker Desktop cannot start its Linux engine.



\*\*Input:\*\*



\- Docker reports that dockerDesktopLinuxEngine cannot be found.

\- Windows Subsystem for Linux is not installed.

\- CPU virtualization is enabled.

\- The operating system is Windows 11.



\*\*Constraints:\*\*



\- Do not reinstall Windows.

\- Do not modify the PayLink application.

\- Prefer built-in Windows installation and diagnostic commands.

\- Explain any required system restart.



\*\*Expected Output:\*\*



1\. Identify the missing dependency.

2\. Provide commands to install WSL 2.

3\. Explain the restart requirement.

4\. Provide commands to verify WSL and Docker Engine availability.



\### 4.11 Improved Solution



WSL was installed using:



```powershell

wsl --install

```



Windows was restarted to apply the required changes.



The environment was then verified:



```powershell

wsl --status

wsl --version

docker info --format "{{.ServerVersion}}"

```



Docker returned:



```text

29.5.3

```



\### 4.12 Verification Results



\- WSL version 3.0.5.0 was installed.

\- Default WSL version was 2.

\- Docker Engine became available.

\- Docker successfully pulled the PostgreSQL image.

\- Docker successfully built and started the PayLink application.



\*\*Observed Improvement:\*\*



The refined troubleshooting process identified the missing system dependency instead of repeatedly attempting to restart Docker Desktop.



\*\*Final Verdict: FIXED\*\*



\---



\# 5. Verification of AI-Generated Work



The following table records the actual verification activities performed during Phase 1.



| Verification Area | Verification Method | Observed Result |

|---|---|---|

| Python Environment | Python and pip version commands | Python 3.12.10 |

| FastAPI Application | Local application and Swagger UI | Successfully started |

| Automated Tests | Pytest | 2 tests passed |

| Code Quality | Ruff | All checks passed |

| Docker Image | Docker Compose build | Successfully built |

| API Container | Docker Compose status | Running |

| PostgreSQL Container | Docker health check | Healthy |

| Database Connectivity | `SELECT 1` | Successful |

| Clean Clone | Fresh GitHub clone | Successfully built and started |

| GitHub Actions | Workflow runs | Successful |

| Pull Request Review | Teammate review | DevOps PR reviewed and merged |



The successful clean clone test demonstrated that the project could be built and executed independently of the original local development environment.



\---



\# 6. AI Evaluation and Reflection



\## 6.1 What Worked Well



\- Structured prompts produced more relevant technical guidance.

\- Providing actual PowerShell error messages improved troubleshooting.

\- Dividing complex tasks into smaller steps made implementation easier to verify.

\- Specifying technical constraints reduced unnecessary modifications.

\- Testing a fresh GitHub clone provided stronger evidence than relying only on the original development environment.



\## 6.2 What Required Correction



\- The initial Dockerfile instructions did not sufficiently account for Windows filename extensions.

\- The initial Docker troubleshooting did not identify the missing WSL dependency.

\- Some generated instructions needed additional environment-specific verification.

\- A successful local application test did not automatically prove that Docker Compose or GitHub Actions would work independently.



\## 6.3 Lessons Learned



1\. \*\*Specificity:\*\* Include the actual environment, framework, versions and error messages.

2\. \*\*Decomposition:\*\* Solve one technical problem at a time.

3\. \*\*Constraints:\*\* Clearly state what files and application logic must remain unchanged.

4\. \*\*Iteration:\*\* Improve incomplete answers using targeted follow-up prompts.

5\. \*\*Verification:\*\* Validate results through executable commands and actual test output.



\## 6.4 Conclusion



AI assisted the implementation of the PayLink DevOps foundation, including Python environment preparation, Docker configuration, troubleshooting, CI pipeline creation and testing.



However, the project demonstrated that AI-generated instructions are not automatically correct.



The most important lesson was that the developer must understand the generated solution, identify its limitations, improve the prompt when necessary and verify the final result before committing changes.



\*\*AI was used as an engineering assistant, while technical decisions, validation and responsibility for the committed work remained with Khaled.\*\*



# Phase 2 — Additional AI-Assisted Work (session summaries)

The following entries are reconstructed summaries of the actual Phase 2 review/implementation work, not verbatim chat transcripts. The team should add exact prompts and author names from its own records where required.

| Date | Author | Stage | Tool / model | Prompt summary | Answer summary | Verdict and reason |
|---|---|---|---|---|---|---|
| 2026-12-18 | C | ElectroCo v2 review | ChatGPT | Review ElectroCo integration against the change request: field rename, integer piasters and signed requests; preserve core payment interfaces. | Proposed a versioned JSON wire contract, exact Decimal-to-piaster conversion and HMAC request signing at the adapter boundary. | Fixed/accepted for the mock contract; assignment does not specify literal field names or signature algorithm, so the selected contract is explicitly documented as project-defined. |
| 2026-12-18 | C | TopUpNet callback | ChatGPT | Complete the asynchronous TopUpNet flow from accepted response through signed callback to payment outcome, including duplicate delivery. | Proposed callback POST, HMAC timestamp verification, durable callback receipt and reuse of payment outcome service. | Fixed; the earlier payload-only mock was rejected because it did not deliver the callback. In-memory duplicate detection was also rejected because it does not survive restart. |
| 2026-12-18 | C | Callback idempotency | ChatGPT | Make duplicate TopUpNet callback delivery unable to capture or release funds twice. | Proposed a unique persisted callback ID and state guard around Unknown payments. | Accepted with review; callback receipts are durable and wallet/payment services remain the authority for ledger transitions. |
| 2026-12-18 | C | Local deployment | ChatGPT | Add main-branch local deployment, post-deploy health check and rollback while retaining CI on every push. | Proposed a self-hosted runner-labelled deployment job with compose rebuild and previous-commit rollback. | Fixed; GitHub-hosted runners cannot deploy to a team laptop, so the job explicitly requires a registered `paylink-local` self-hosted runner. |
| 2026-12-18 | C | Documentation review | ChatGPT | Close the Phase 2 documentation gaps without inventing team approvals, TDD history, benchmark numbers or demo evidence. | Proposed architecture quality analysis, pattern catalogue, deployment comparison, prompt summaries and timed demo script. | Accepted with limitations; historical evidence, team sign-off, actual benchmark and video must be supplied by the team, not fabricated. |

## Five suggestions rejected or corrected

1. **Rejected:** return the TopUpNet callback payload to the test/operator only. **Why:** this never exercises the PayLink callback receiver; the mock now POSTs to the configured callback URL.
2. **Rejected:** keep callback duplicate IDs only in an in-memory dictionary. **Why:** a process restart would forget them; the receiver persists callback receipts under a unique database constraint.
3. **Corrected:** assume an official ElectroCo v2 field/signature contract exists in the brief. **Why:** the brief only states renamed fields, piasters and request signing; this repository defines a clearly labelled mock contract rather than claiming vendor authenticity.
4. **Rejected:** use floating-point multiplication for piaster conversion. **Why:** monetary precision requires `Decimal` and exact integer conversion.
5. **Corrected:** deploy from a GitHub-hosted runner to the team's local Docker host. **Why:** hosted runners cannot reach a laptop by default; the deployment job uses an explicitly registered self-hosted runner.
