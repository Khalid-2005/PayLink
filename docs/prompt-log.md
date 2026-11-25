

\# PayLink - AI Prompt Log



Author: DevOps / Setup Lead

AI Tool: ChatGPT (GPT-6.2)

Phase: Phase 1



| Date | Author | Stage | Tool and Model | Prompt | Summary of Answer | Verdict and Reason |

|---|---|---|---|---|---|---|

| 2026-11-24 | Student 3 | Environment Setup | ChatGPT - GPT-6.2 | Help me prepare a Python FastAPI development environment for the PayLink project on Windows. | Provided commands to create a virtual environment and install FastAPI, SQLAlchemy, PostgreSQL driver, Pytest, HTTPX and Ruff. | Accepted: The environment was configured and all required packages were installed successfully. |

| 2026-11-24 | Student 3 | Docker Setup | ChatGPT - GPT-6.2 | Create a Dockerfile and Docker Compose configuration for FastAPI and PostgreSQL. | Generated Docker configuration for the API and PostgreSQL services. | Fixed: The initial Dockerfile creation instructions did not account for Windows Notepad automatically adding the .txt extension. The file was renamed to Dockerfile and the build succeeded. |

| 2026-11-24 | Student 3 | Docker Troubleshooting | ChatGPT - GPT-6.2 | Docker cannot connect to dockerDesktopLinuxEngine. Help me identify the cause on Windows. | Initially investigated Docker Desktop and virtualization, then checked WSL status and identified that WSL was not installed. | Fixed: The initial troubleshooting needed an additional WSL check. WSL 2 and VirtualMachinePlatform were installed, Windows was restarted, and Docker Engine started successfully. |

| 2026-11-24 | Student 3 | CI/CD | ChatGPT - GPT-6.2 | Create a GitHub Actions workflow for Python 3.12 that installs dependencies, runs Ruff and Pytest, validates Docker Compose and builds the Docker image. | Generated a CI workflow triggered by pushes and pull requests. | Accepted: The workflow was pushed to GitHub and the CI check completed successfully. |

| 2026-11-25 | Student 3 | Clean Clone Verification | ChatGPT - GPT-6.2 | Verify that a fresh clone of PayLink can build and run using Docker Compose without relying on the original local environment. | Provided a clean clone procedure and commands to verify containers, tests, linting and PostgreSQL. | Fixed: The first Docker Compose attempt failed because Docker Engine had not started after restarting Windows. Starting Docker Desktop and verifying docker info resolved the issue. |



\## Reflection



AI helped accelerate environment setup, Docker configuration, CI pipeline creation and troubleshooting.



However, AI-generated instructions required verification on the actual Windows environment.



The most important lesson was to inspect command output, verify file names, check Docker Engine availability and test the project from a clean GitHub clone before accepting the results.



