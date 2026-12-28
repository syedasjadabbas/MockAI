# Deploying MockAI

The frontend runs on Vercel. The backend, with the full AI models, runs on one AWS EC2 server. The database stays on MongoDB Atlas.

```text
Browser ──HTTPS──> Vercel (React app)
   │
   └─────HTTPS──> AWS EC2: Caddy ──> FastAPI + AI models ──> MongoDB Atlas
```

| File | Purpose |
| :--- | :--- |
| [`frontend/vercel.json`](../frontend/vercel.json) | Vercel build settings and page routing |
| [`backend/Dockerfile.aws`](../backend/Dockerfile.aws) | Backend image with all the AI models inside |
| [`deploy/aws/docker-compose.yml`](../deploy/aws/docker-compose.yml) | Runs the backend and Caddy |
| [`deploy/aws/Caddyfile`](../deploy/aws/Caddyfile) | HTTPS certificate and forwarding |
| [`deploy/aws/.env.example`](../deploy/aws/.env.example) | Server settings to fill in |
| [`deploy/aws/setup.sh`](../deploy/aws/setup.sh) | Prepares a new server, run once |
| [`deploy/aws/deploy.sh`](../deploy/aws/deploy.sh) | Builds, starts and updates the backend |

## Cost

These are estimates for the Mumbai region from December 2026. Check the [AWS pricing calculator](https://calculator.aws) before you start.

| Item | Approximate cost |
| :--- | :--- |
| `m7i-flex.large` server (2 vCPU, 8 GB) | $0.10 per hour while running |
| Public IP address | $0.005 per hour, also while the server is stopped |
| 30 GB disk | About $3 per month, also while the server is stopped |

Running all day, every day costs about $80 a month, so a $100 credit lasts a little over a month. **Stop the server whenever you don't need it.** Stopped, it costs about $0.25 a day.

On the newer AWS free plan (accounts created from 15 July 2025), `m7i-flex.large` can be paid for with credits. The plan ends after 6 months or when the credits run out. Older accounts pay for this server type, so check your account first.

Create a budget alert before anything else: **Billing and Cost Management → Budgets → Create budget**.

## 1. Create the AWS server

In the EC2 console, choose a region close to your users, such as Mumbai (`ap-south-1`), then **Launch instance**:

| Setting | Value |
| :--- | :--- |
| Image | Ubuntu Server 24.04 LTS, 64-bit (x86) |
| Instance type | `m7i-flex.large` |
| Key pair | Create one and keep the `.pem` file safe |
| Storage | 30 GB, gp3 |

Security group, inbound rules:

| Port | Source | Why |
| :--- | :--- | :--- |
| 22 (SSH) | My IP | Your access to the server |
| 80 (HTTP) | Anywhere | Certificate checks and redirect to HTTPS |
| 443 (HTTPS) | Anywhere | The API |

Don't open port 8000.

Then go to **Elastic IPs → Allocate**, and associate the address with the server, so that it doesn't change after a restart.

## 2. Give the server a web address

The backend needs its own HTTPS address, because browsers block a secure Vercel page from calling an insecure server.

Create a free name at [duckdns.org](https://www.duckdns.org), for example `mockai-api`, and set its IP to your Elastic IP. If you own a domain, add an `A` record instead. For a quick start without an account, `sslip.io` also works: the Elastic IP `1.2.3.4` becomes `1-2-3-4.sslip.io`.

## 3. Allow the server in MongoDB Atlas

In Atlas, open **Network Access → Add IP Address** and enter the Elastic IP.

## 4. Create the Vercel project

1. In Vercel, choose **Add New → Project** and import this repository.
2. Set **Root Directory** to `frontend`.
3. Add these environment variables, using the address from step 2:

| Name | Value |
| :--- | :--- |
| `VITE_API_BASE` | `https://mockai-api.duckdns.org` |
| `VITE_API_URL` | `https://mockai-api.duckdns.org/admin` |
| `VITE_GOOGLE_CLIENT_ID` | Your Google client ID |

Also put the backend address in the `Content-Security-Policy` line of [`frontend/vercel.json`](../frontend/vercel.json), in place of `https://16-4-9-37.sslip.io`. The browser blocks calls to any other address.

4. Deploy, and note the site address, such as `https://your-project.vercel.app`.

These values are built into the site. If you change one, redeploy.

## 5. Start the backend

Connect to the server:

```bash
ssh -i your-key.pem ubuntu@YOUR_ELASTIC_IP
```

Get the code and prepare the server:

```bash
git clone https://github.com/syedasjadabbas/MockAI.git
cd MockAI
bash deploy/aws/setup.sh
exit
```

Connect again, then fill in the settings. The file explains each one:

```bash
cd MockAI
cp deploy/aws/.env.example deploy/aws/.env
chmod 600 deploy/aws/.env
nano deploy/aws/.env
```

`FRONTEND_URL` and `ALLOWED_ORIGINS` must be your main Vercel address. Preview addresses that Vercel creates for other branches won't be able to reach the backend.

Build and start:

```bash
bash deploy/aws/deploy.sh
```

The first build downloads several gigabytes, so it takes a while. Later updates that only change code are much faster.

## 6. Allow Google Sign-In

In the Google Cloud console, open **APIs & Services → Credentials**, choose your OAuth client, and add the Vercel address under **Authorized JavaScript origins**.

## 7. Check that it works

1. Open `https://mockai-api.duckdns.org/health`. It should show `"status":"ok"`.
2. Open the Vercel site, refresh on an inner page such as `/login`, and sign in.
3. Do one full interview with camera and microphone, and open the results.
4. On the server, check that the full models are active:

```bash
cd MockAI/deploy/aws && docker compose logs backend | grep "Startup check"
```

The list should include `AI profile = report`, and `deepface` in the facial pipeline line.

> [!IMPORTANT]
> Do step 3 well before the presentation. Without a Google Cloud key, speech recognition uses a free Google endpoint that can limit or refuse requests, especially from cloud servers. If transcription fails, add a key with `GOOGLE_APPLICATION_CREDENTIALS`.

## Everyday use

**Update after pushing new code** (Vercel updates by itself):

```bash
cd MockAI && bash deploy/aws/deploy.sh
```

The script checks the disk first. If there isn't room for the old and new versions together, usually after a package change, it removes the old one before building. The backend is then offline for about 10 minutes, so don't update right before a demo.

**See the logs:**

```bash
cd MockAI/deploy/aws && docker compose logs --tail 100 -f backend
```

**Save credits:** in the EC2 console, choose **Instance state → Stop**. After **Start**, the backend comes back by itself; allow a few minutes for the models to load.

**When the project is finished:** terminate the server *and* release the Elastic IP. Recordings are stored on the server's disk, so terminating it deletes them.

## Problems

| What you see | What to check |
| :--- | :--- |
| The site loads, but every request fails | `VITE_API_BASE` on Vercel, and `ALLOWED_ORIGINS` on the server |
| The browser warns about the certificate | The domain points to the Elastic IP, and ports 80 and 443 are open. See `docker compose logs caddy`. |
| `/health` shows `"database":"error"` | The Elastic IP is allowed in Atlas, and `MONGO_URI` is correct |
| Sign-up codes don't arrive | `SMTP_EMAIL`, and that `SMTP_PASSWORD` is a Gmail app password |
| Google Sign-In shows an origin error | Step 6 |
| Recordings fail to save | `MEDIA_ENCRYPTION_KEY` was made with the exact command in `.env.example` |

To go back at any time, run MockAI on your own computer as described in the [README](../README.md#getting-started). Nothing here changes the local setup.
