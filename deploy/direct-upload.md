# Direct photo upload

The web app requests `POST /api/v1/jobs/uploads` with capture metadata, file size
and `.jpg`/`.png` extension. It PUTs the original bytes to the returned signed
Storage URL, then POSTs the returned ticket to `/api/v1/jobs/uploads/complete`.
No server key is sent to the app. The receipt expires after 15 minutes, binds the
owner and metadata, and repeated completion returns the same job without
resubmitting AI work. Storage upload URLs do not permit overwrites.

Render checks the stored size without downloading the photo. The GPU worker
checks the original format, complete image decode and capture dimensions before
person detection. Invalid images use the existing failed-job error flow.

Deploy the updated worker backend first, then Render `main`, then the web app.
Existing environment variable names and values are sufficient. Old clients and
local backends retain `POST /api/v1/jobs` multipart support; the web app falls
back to that route when the direct-upload route is unavailable.
