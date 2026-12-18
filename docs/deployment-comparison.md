# Deployment Options Comparison

| Option | Cost profile | Scaling | Risk / operations | Fit for this project |
|---|---|---|---|---|
| Local Docker Compose | Lowest direct cost; uses team hardware | Manual; suitable for demo and grading | Depends on laptop availability and local secrets | Required baseline and simplest reproducible demo |
| Cloud VM + Docker Compose | Fixed monthly VM, disk and bandwidth cost | Vertical scaling; manual horizontal scaling | Team owns OS patching, backups, firewall and recovery | Straightforward next step with low migration effort |
| Managed container platform | Usually higher and usage-dependent | Built-in replicas/autoscaling and managed health | Less host maintenance, but platform/network configuration and vendor dependency | Better for sustained traffic and independent worker scaling |

No provider-specific prices are stated because region, instance size, uptime and date materially change pricing. Before submission, record dated estimates for the chosen providers and the actual project resource profile.


## Indicative cost assumptions (USD/month)

These are planning bands for a small teaching/demo workload, not provider quotes; actual region, storage, traffic, backups and availability tier change prices.

| Option | Indicative monthly cost | Scaling | Main cost/risk driver |
|---|---:|---|---|
| Local laptop / Docker Compose | $0 incremental cloud spend (hardware and electricity excluded) | Manual, bounded by laptop resources | Laptop availability, power/network and local backup |
| Small cloud VM + Compose | approximately $10–$40 for a small VM and disk | Vertical first; manual replicas | Always-on VM, managed backups and outbound traffic |
| Managed container platform | approximately $30–$150+ for a small always-on footprint | Easier horizontal replicas/autoscaling | Control plane, compute minimums, load balancer, logs and managed database |

For the final report, replace these indicative bands with dated estimates from the selected provider calculator and state the selected region and resource sizes. The assignment does not mandate a cloud provider.
