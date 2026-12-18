# Deployment Options Comparison

| Option | Cost profile | Scaling | Risk / operations | Fit for this project |
|---|---|---|---|---|
| Local Docker Compose | Lowest direct cost; uses team hardware | Manual; suitable for demo and grading | Depends on laptop availability and local secrets | Required baseline and simplest reproducible demo |
| Cloud VM + Docker Compose | Fixed monthly VM, disk and bandwidth cost | Vertical scaling; manual horizontal scaling | Team owns OS patching, backups, firewall and recovery | Straightforward next step with low migration effort |
| Managed container platform | Usually higher and usage-dependent | Built-in replicas/autoscaling and managed health | Less host maintenance, but platform/network configuration and vendor dependency | Better for sustained traffic and independent worker scaling |

No provider-specific prices are stated because region, instance size, uptime and date materially change pricing. Before submission, record dated estimates for the chosen providers and the actual project resource profile.
