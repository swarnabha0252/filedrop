# FileDrop

Share a file with a link that expires. Open links start the download immediately. Password-protected links ask the recipient to unlock the file first.

| Choose a file and set access | Copy the share link |
| :---: | :---: |
| ![FileDrop upload form with expiration, download limit and password fields](docs/screenshots/upload.jpg) | ![Successful upload with a Copy Link button and time remaining](docs/screenshots/share.jpg) |

[Run locally](#run-locally) · [Develop](#develop) · [Deploy](#deploy) · [Troubleshoot](#troubleshoot) · [API guide](server/README.md)

## Share a file

1. Drag one file onto the drop zone or click to browse. The default maximum is **100 MB**.
2. Choose **Expire after**. The default is 30 minutes. Choose **Custom** for a specific number of hours and minutes.
3. Optionally set a **download limit**. Enter `1` for a single download or leave it blank for unlimited downloads until expiry. The recipient's page hides the limit and count.
4. Add a password if needed, then click **Drop** and **Copy Link**. Send the password separately.

Anyone with an open link can download the file. A download counts when the server starts sending it, even if the transfer is interrupted. Link previews and automated scanners can use up a single-use link. Use a password for those shares.

## Run locally

FileDrop uses React, Vite and Tailwind CSS for the interface, FastAPI for uploads and downloads, and PostgreSQL for metadata. The files themselves live on disk.

Install **Node.js 22.12+**, **Python 3.12**, and **PostgreSQL** with its command-line tools. Start PostgreSQL before continuing.

### 1. Build the frontend

```sh
git clone https://github.com/swarnabha0252/filedrop.git
cd filedrop
npm ci
npm run build
```

### 2. Prepare the backend

Run these commands from the repository root. Skip `createdb` if the database already exists. Keep your existing `.env` if you already configured FileDrop.

**Windows PowerShell**

```powershell
cd server
createdb -h localhost -U postgres filedrop
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
if (!(Test-Path .env)) { Copy-Item .env.example .env }
```

**macOS or Linux**

```sh
cd server
createdb -h localhost -U postgres filedrop
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
test -f .env || cp .env.example .env
```

Edit `server/.env` to match your PostgreSQL account. Replace the password placeholder and URL-encode any special characters in the credentials. Keep this file private.

```dotenv
DATABASE_URL=postgresql+asyncpg://postgres:YOUR_PASSWORD@localhost:5432/filedrop
FRONTEND_URL=http://localhost:8000
ALLOWED_ORIGINS=["http://localhost:8000"]
```

### 3. Start FileDrop

From `server/` with the virtual environment active, run migrations on the new database and start the app.

```sh
python -m alembic upgrade head
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Open **[FileDrop](http://localhost:8000)**. Try uploading a small text file, copy its link and open it in a private window. The browser should start downloading immediately. Repeat with a password to check the unlock prompt.

A localhost link works only on the machine running FileDrop. See [Deploy](#deploy) before sharing with someone on another device.

## Develop

For live reload, set `FRONTEND_URL=http://localhost:5173` and `ALLOWED_ORIGINS=["http://localhost:5173"]` in `server/.env`. Run the following in separate terminals.

| Directory | Command |
| --- | --- |
| `server/` with the virtual environment active | `python -m uvicorn app.main:app --reload --port 8000` |
| Repository root | `npm run dev` |

Open [the Vite frontend](http://localhost:5173). Vite forwards `/api/` requests to FastAPI on port 8000.

### Run checks

```sh
# From the repository root, with the Python environment active
npm run lint
npm run build
cd server
python -m pip install -r requirements-test.txt
python -m pytest -q
```

Tests use in-memory SQLite and temporary upload directories. Build the frontend first so the suite also checks the production browser routes.

## Deploy

- **Serve the app and API together.** Build the frontend before starting FastAPI. Include the root `dist/` directory alongside `server/`. Route traffic through an HTTPS reverse proxy and preserve the public host and protocol.
- **Configure public URLs.** Set `APP_ENV=production`, `FRONTEND_URL` to your HTTPS site origin and `ALLOWED_ORIGINS` to a JSON array of trusted frontend origins. For separate hosting, set `VITE_API_URL` to the public API origin before building and rewrite `/f/*` to the frontend's `index.html`.
- **Keep uploads on persistent storage.** Set `LOCAL_STORAGE_PATH` to a writable directory outside the web root. All workers need access to the same files. Ephemeral serverless disks can lose uploads between requests. Only local storage is implemented.
- **Plan for expiry.** Expired links stop working immediately. The background job checks for expired files every 3,600 seconds by default. A download limit restricts access without immediately deleting the file.
- **Protect share links.** Avoid recording full share URLs and verification tickets in access logs. Passwords are hashed with Argon2. Uploaded files are stored as supplied.

See [the configuration example](server/.env.example) for size, cleanup and upload rate settings.

## Troubleshoot

| Symptom | What to check |
| --- | --- |
| The homepage returns JSON or a 404 | Run `npm run build` at the repository root and restart FastAPI. Open `/` for the interface. The health and metadata endpoints return JSON by design. |
| A recipient cannot open the link | Check for `localhost` in the link, the public origin settings, and the frontend rewrite for `/f/*`. |
| Upload returns 413 | Check `MAX_FILE_SIZE_MB` and allow room for multipart overhead in the reverse proxy's request limit. |
| Upload returns 415 | FileDrop checks file contents. Try a supported text document, PDF, image, Office document or archive. |
| The file is unavailable | The link may have expired, been deleted or reached its download limit. If fresh links fail, check that the storage directory persists across requests. |
| The server cannot connect to PostgreSQL | Confirm that PostgreSQL is running, the database exists, and the URL in `server/.env` matches your credentials. |
