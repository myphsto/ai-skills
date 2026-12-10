# ai-skills

Agent skills for AI development tools.

## Skills

| Skill | Description |
|-------|-------------|
| powershell-master | Complete PowerShell expertise across all platforms |
| powershell-security | Modern PowerShell security practices |
| powershell-75-features | PowerShell 7.5/7.6 features |
| powershell-2025-changes | PowerShell breaking changes and migrations |
| powershell-shell-detection | Cross-shell compatibility on Windows |
| win11-admin | Windows 11 administration and hardening |
| skill-creator | Guide for creating effective skills |
| skill-installer | Install skills from GitHub repos |
| lm-studio-tuning | Context/KV tuning and client sync for LM Studio |

## Linux sysadmin (33 skills)

Debian/Ubuntu and RHEL-family server operations. Each skill is standalone
with its own references and evals; `linux-sysadmin` is the routing hub.
Thirty-two skills are adapted from the MIT-licensed
[peterbamuhigire/linux-skills](https://github.com/peterbamuhigire/linux-skills)
project (credit kept in each skill's `metadata.source`); `linux-zfs` is
original.

| Skill | Description |
|-------|-------------|
| linux-sysadmin | Routing hub: picks the right specialist skill |
| linux-server-provisioning | Interactive first-boot setup of a fresh server |
| linux-cloud-init | Unattended bootstrap via user-data / autoinstall / Kickstart |
| linux-package-management | apt/dnf/snap/Flatpak install, pinning, removal |
| linux-service-management | systemd units, timers, logs, restart policy |
| linux-access-control | Users, groups, SSH keys, sudo/wheel, PAM, SELinux users |
| linux-firewall-ssl | UFW/firewalld policy and Certbot/TLS |
| linux-intrusion-detection | fail2ban operation and rkhunter/chkrootkit checks |
| linux-network-admin | Interfaces, addresses, routes, client DNS, NTP |
| linux-dns-server | BIND/Unbound authoritative or recursive DNS |
| linux-mail-server | Postfix/Exim/Dovecot, queues, SPF/DKIM/DMARC |
| linux-webstack | Nginx/Apache/PHP-FPM/Node.js platform |
| linux-site-deployment | Deploy one site to an existing web host |
| linux-mysql-mariadb | MySQL/MariaDB secure setup, tuning, backup, PITR |
| linux-postgresql | PostgreSQL setup, pg_hba, WAL, backup, PITR |
| linux-inmemory-stores | Redis/Memcached secure setup and eviction |
| linux-container-engine | Docker/Podman install, hardening, registries |
| linux-container-deployment | Running and supervising containers/Compose/Quadlet |
| linux-image-hygiene | Measured Docker/Podman storage reclamation |
| linux-virtualization | KVM/libvirt VMs and LXD system containers |
| linux-disk-storage | Disk/inode pressure, cleanup, swap, NFS/CIFS mounts |
| linux-filesystem-snapshots | LVM/Btrfs snapshots, consistency, rollback |
| linux-zfs | ZFS pools, datasets, snapshots, replication, tuning |
| linux-rsync-sync | rsync copies, mirrors, offsite transfers, verify |
| linux-archive-integrity | Metadata-preserving tar archives, sign, restore |
| linux-disaster-recovery | Restore MySQL/files/config/boot from verified backups |
| linux-repo-sync | Unattended Git repo updates preserving local work |
| linux-system-monitoring | Read-only host-health snapshot |
| linux-log-management | Time-bounded log inspection and logrotate retention |
| linux-troubleshooting | Cross-subsystem incident triage and routing |
| linux-perf-profiling | load/vmstat/iostat/perf evidence before tuning |
| linux-sysctl-tuning | Persistent sysctl changes from measured evidence |
| linux-kernel-modules | Load/unload/parameterise/blacklist modules |

## Installation

```sh
scripts/link-skills.sh
```

Links each skill as an individual entry in `~/.agents/skills`, leaving room for other tools' skills alongside. Safe to re-run: existing entries are never rewritten or removed, only missing links are created. Works on Linux and Windows Git Bash.
