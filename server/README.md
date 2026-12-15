# FileDrop API

Follow the [setup guide](../README.md#run-locally), then open the [interactive API documentation](http://localhost:8000/docs). Run backend commands from `server/` so the settings loader finds `.env`.

## Upload a file

This example shares a text file for an hour and allows two downloads. On Windows PowerShell, use `curl.exe` and put the command on one line.

```sh
curl -F "file=@./notes.txt" -F "expiry=3600" -F "download_limit=2" http://localhost:8000/api/v1/files
```

The request uses multipart form data. Provide `file` and a positive `expiry` in seconds. Omit `download_limit` for unlimited downloads until expiry. The response includes a public `download_url` and a private `delete_token`. Share only the URL. Keep the deletion credential if you need to revoke access before expiry.

## Endpoints

| Method | Path | Behavior |
| --- | --- | --- |
| POST | `/api/v1/files` | Accepts a file and expiry in seconds. Returns 201 on success. |
| GET | `/api/v1/files/{token}` | Returns the filename, size, MIME type, expiry, download count and limit. |
| GET | `/api/v1/files/{token}/download` | Starts the download immediately and counts it against any limit. |
| DELETE | `/api/v1/files/{token}` | Accepts `{"delete_token":"..."}` to revoke access and remove the file. |
| GET | `/health` | Reports that the API is running. |

API clients should request JSON for metadata and errors. Opening an unavailable download in a browser redirects to the user-facing page. Expired or exhausted links return 410 to API clients.

## Upgrading older clients

File passwords have been removed. Uploads that still send a `password` field return HTTP 400 to prevent accidental public sharing. Only omit the field if anyone with the link should be able to download the file.

Previously protected links remain inaccessible, including through old verification URLs. Their files follow the existing expiration and cleanup schedule. No database migration is needed.

## Operations

Use [the environment template](.env.example) to configure PostgreSQL and persistent local storage. For a pooled database, set `DATABASE_URL_UNPOOLED` to the direct connection for migrations. The application schedules expiry cleanup while running. Upload rate limits apply per client IP and per server process.

See [testing](../README.md#run-checks) and [deployment](../README.md#deploy) for the full workflow.
