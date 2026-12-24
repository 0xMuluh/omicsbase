# The engine on your own server

An OmicsBase install runs notes' R on the machine it is installed on. To run it on a bigger
machine instead, start the engine there and point the install at it. Nothing on the server
needs to reach the install, so the install can stay on a laptop behind a home router.

On the server (Docker with Compose, a DNS name pointing at it, ports 80 and 443 open):

```bash
mkdir omicsbase-engine && cd omicsbase-engine
for f in docker-compose.yml Caddyfile .env.example; do
  curl -fsSLO https://raw.githubusercontent.com/0xMuluh/omicsbase/main/local/engine-server/$f
done
cp .env.example .env
mkdir -p data/projects data/engine-cache
chmod 2770 data/projects  # closed to the server's other accounts
```

In `.env`, set `ENGINE_DOMAIN` to the server's name, `OMICSBASE_ENGINE_SECRET` to the value
in the install's `.env`, and `UID` and `GID` to the output of `id -u` and `id -g`. Then `docker compose up -d`; Caddy gets the HTTPS certificate.

On the install, add `ENGINE_URL=https://<the server's name>` to `.env` and run
`docker compose up -d`. New notes run on the server; files of notes made before stay on the
machine that ran them.

A server set up before December 2026 ran the engine as root. Before updating it, give its
files to your user and add `UID` and `GID` to `.env`:

```bash
sudo chown -R "$(id -u):$(id -g)" data/projects data/engine-cache
```

The engine there refuses to start R where the kernel offers no Landlock (Linux 5.13 or
newer with Landlock enabled), because notes from several people share it.
