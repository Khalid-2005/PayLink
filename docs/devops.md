

\# PayLink - DevOps Documentation



\## 1. Overview



This document describes the DevOps setup for the PayLink project, including the development environment, Docker configuration, CI pipeline, and clean clone verification.



\## 2. Technology Stack



\- Python 3.12

\- FastAPI

\- PostgreSQL 16

\- SQLAlchemy

\- Docker

\- Docker Compose

\- Pytest

\- Ruff

\- Git and GitHub

\- GitHub Actions



\## 3. Project Structure



```text

PayLink/

├── app/

│   ├── \_\_init\_\_.py

│   └── main.py

├── tests/

│   └── test\_health.py

├── .github/

│   └── workflows/

│       └── ci.yml

├── Dockerfile

├── docker-compose.yml

├── requirements.txt

├── pyproject.toml

├── .dockerignore

├── .gitignore

└── README.md

```



\## 4. Docker Configuration



The project uses Docker Compose to run two services:



\### API Service



\- Built from the project Dockerfile.

\- Uses Python 3.12.

\- Runs the FastAPI application through Uvicorn.

\- Exposes port 8000.



\### Database Service



\- Uses PostgreSQL 16.

\- Database name: paylink.

\- Includes a persistent Docker volume.

\- Uses a health check to verify database readiness.



\## 5. Running the Project



Start the application and database:



```bash

docker compose up --build -d

```



Check running containers:



```bash

docker compose ps

```



Stop containers:



```bash

docker compose down

```



\## 6. Testing and Code Quality



Run automated tests:



```bash

python -m pytest

```



Run code quality checks:



```bash

ruff check .

```



The initial test suite contains two tests:



\- Health endpoint test.

\- Home endpoint test.



\## 7. CI Pipeline



GitHub Actions is configured in:



`.github/workflows/ci.yml`



The workflow runs on:



\- Push events.

\- Pull request events.

\- Manual workflow dispatch.



The pipeline performs:



1\. Repository checkout.

2\. Python 3.12 setup.

3\. Dependency installation.

4\. Ruff lint checks.

5\. Pytest execution.

6\. Docker Compose configuration validation.

7\. Docker image build.



\## 8. Branching and Pull Request Strategy



The main branch is the primary integration branch.



Development changes are created in separate feature branches.



Pull Requests are used to propose changes to main.



The team follows manual code review before merging.



GitHub branch protection settings were configured, but enforcement is limited by the current GitHub plan for private repositories.



\## 9. Clean Clone Verification



A fresh copy of the repository was cloned from GitHub using the feature/ci-pipeline branch.



The project was successfully built and started using Docker Compose.



Verification results:



\- FastAPI container: Running.

\- PostgreSQL container: Healthy.

\- Pytest: 2 tests passed.

\- Ruff: All checks passed.

\- PostgreSQL query SELECT 1: Successful.



\## 10. Conclusion



The initial DevOps foundation is established.



The project can be cloned from GitHub, built using Docker, and started with Docker Compose.



Automated linting, testing, and Docker image building are integrated into GitHub Actions.



