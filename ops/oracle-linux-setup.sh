#!/usr/bin/env bash
set -euo pipefail

# Oracle Linux 8/9 bootstrap for Deployd + FastAPI + React + PostgreSQL + Nginx
sudo dnf update -y
sudo dnf install -y oracle-epel-release-el9 || sudo dnf install -y oracle-epel-release-el8
sudo dnf install -y git nginx postgresql-server certbot python3-certbot-nginx python3.12 python3.12-pip

echo "Checking deployment prerequisites..."
command -v git >/dev/null
command -v systemctl >/dev/null
if command -v docker >/dev/null; then
  docker compose version || echo "Docker Compose plugin not available; Compose mode will remain unavailable."
else
  echo "Docker not found; install Docker separately to use Compose mode."
fi

# Initialize PostgreSQL
if [ ! -d /var/lib/pgsql/data/base ]; then
  sudo postgresql-setup --initdb
fi
sudo systemctl enable --now postgresql

# Open HTTP/HTTPS in firewalld
sudo firewall-cmd --permanent --add-service=http
sudo firewall-cmd --permanent --add-service=https
sudo firewall-cmd --reload

# Allow Nginx to proxy_pass to local FastAPI ports under SELinux
sudo setsebool -P httpd_can_network_connect 1

# Persist journald logs on disk with a 2 GB cap
sudo mkdir -p /var/log/journal
sudo sed -i 's/^#Storage=.*/Storage=persistent/' /etc/systemd/journald.conf
sudo sed -i 's/^#SystemMaxUse=.*/SystemMaxUse=2G/' /etc/systemd/journald.conf
sudo systemctl restart systemd-journald

# App directories
sudo mkdir -p /opt/apps /var/www
sudo chown -R opc:opc /opt/apps /var/www

sudo systemctl enable --now nginx
echo "Oracle Linux setup complete."
