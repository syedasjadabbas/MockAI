#!/usr/bin/env bash
# Prepares a new Ubuntu 24.04 EC2 server: Docker and 4 GB of swap. Run once.
set -euo pipefail

sudo apt-get update
sudo apt-get install -y docker.io docker-buildx docker-compose-v2 git
sudo systemctl enable --now docker
sudo usermod -aG docker "$USER"

if [ ! -f /swapfile ]; then
    sudo fallocate -l 4G /swapfile
    sudo chmod 600 /swapfile
    sudo mkswap /swapfile
    sudo swapon /swapfile
    echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab >/dev/null
fi

echo "Done. Log out and back in, then follow the next step in docs/DEPLOYMENT.md."
