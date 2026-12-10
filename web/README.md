# RockTalk web app

The site at rocktalk.gtfscast.com (#191). It's a static build (Vite, React and TypeScript) that
calls the API under `/api` and reads the map tiles from `/tiles`, both on the same origin.
Anyone can explore the map: pan, zoom, and click a polygon for its unit, from the public tiles and
their static files (docs/tile_schema.md). A box's report, unit search, saved reports and what the
API holds behind the sign-in (source attributes, restricted descriptions) need a free account
(#181). Where Explore needs one it says what for, offers "Create a free account" and "Sign in", and
comes back to the same box or search, at the same view. Nobody pastes an API key or a token into
the browser.

| Page | Path | What it does |
|---|---|---|
| Landing | `/` | Explore the map, create a free account, or sign in. Signed in, it goes straight to Explore. Pages that need an account send you here to sign in first. |
| Explore | `/explore` | The geologic map, ported from the old `/map` page (which redirects here). Draw a box to list the maps in it, search unit descriptions, or click a polygon for its unit and attributes. A box's results can be saved as a report. Maps (top right) lists the maps in view and turns any of them off, to see one beneath another (`src/explore/MapsControl.tsx`); a polygon's popup can turn its map off too. The same control narrows the whole map to one band of map scales, one publisher's maps, or one of its series (`src/explore/series.ts`), for the tab. Public; signed out, Draw box and Search ask for an account. `?draw=1` starts drawing a box; `?report=<id>` shows a saved report on the map; `?box=w,s,e,n` (with `&classification=`) runs a box's report and `?q=` a search, which is how sign-in comes back to them (`src/explore/links.ts`). The view is in the hash, `#map=zoom/lat/lon`. |
| Reports | `/reports` | Your saved reports, newest first, with their status and a download for the done ones. "New report" opens Explore ready to draw. |
| Report | `/reports/<id>` | One report: its box and options, its progress while it runs, then what it found, a download, and "View on the map". A failed one can be run again. |
| Account | `/account` | Who you're signed in as. Usage limits and API keys for scripts come with #189. |
| Callback | `/callback` | Where the identity provider sends you back after sign-up or login. |

**Reports** are #185's report jobs. Explore saves the box (and its classification filter, and
"include every polygon") with `POST /api/reports`. The pages ask for the job's status every few
seconds while it is queued or running. Downloads ask for a fresh presigned link first, because the
links expire after 15 minutes. The result is shown in the app through `GET /api/reports/{id}/result`
(the presigned link is on S3's origin, which has no CORS rule), up to 5 MB gzipped.

## Develop

Run the API on this machine (README, "API"), then:

```sh
cd web
npm install
npm run dev          # http://localhost:5173; /api and /tiles go to http://localhost:8000
```

`ROCKTALK_API_ORIGIN` points the dev server at another API, such as the live one
(`https://rocktalk.gtfscast.com`).

**Signing in.** The app signs in only through the identity provider: OpenID Connect, the
authorization code flow with PKCE, on Cognito's managed login pages (#188). It needs the login
settings in `.env.example`, in `.env.local` or the environment. The production ones work for the
dev server too:

```sh
aws ssm get-parameter --name /rocktalk-api/web-settings \
  --query Parameter.Value --output text | grep ^VITE_ > .env.local
```

- The Cognito client allows `http://localhost:5173/callback` and `http://localhost:5173/`
  (Terraform `auth_callback_urls` and `auth_logout_urls`).
- "Create a free account" opens Cognito's sign-up page (`VITE_AUTH_SIGNUP_URL`) with the same
  request as a sign-in. Once the email is confirmed, Cognito sends the browser to `/callback` with
  a code.
- The app sends the access token as `Authorization: Bearer`, and renews it with the refresh token
  before it expires.
- A local API checks the tokens if it has the same `AUTH_ISSUER` and `AUTH_AUDIENCE` as
  production (`terraform output auth_issuer`, `auth_client_id`). Otherwise point
  `ROCKTALK_API_ORIGIN` at the live API.
- Without login settings, the dev server shows what's missing, and `npm run build` fails.

## Check

```sh
npm run api-types    # regenerate src/api/schema.d.ts after the API spec changes
npm run typecheck
npm test             # vitest
npm run build        # dist/
```

CI (`.github/workflows/web.yml`) runs all four, and fails if `src/api/schema.d.ts` is out of date
with `docs/openapi.json`.

## Deploy

On a push to `main`, the same workflow runs `deploy.sh` after the checks. It reads the build's
login settings and the bucket's name from Parameter Store (`/rocktalk-api/web-settings`, from
Terraform), builds, and uploads to the bucket CloudFront serves the site from
(`terraform/web.tf`). By hand: `gh workflow run web.yml`, or `AWS_PROFILE=admin ./deploy.sh`.
`docs/deploy.md`, "Web app", has the rest.

### On Vercel

`vercel.json` makes the same build deployable to Vercel, for rocktalk.andrewkoure.com.
- Vercel serves the app's files.
- It passes `/api/*` and `/tiles/*` through to rocktalk.gtfscast.com (CloudFront). The browser
  still sees one origin, so the app needs no changes and the API no CORS.
- Paths without a file extension get `index.html`, as on CloudFront (`terraform/web_pages.js`).
  A missing file is a 404.

Setting it up, once:
1. Apply Terraform. `web_other_origins` lets Cognito send people back to
   `https://rocktalk.andrewkoure.com/callback` and `/`. Without it, sign-in stops at Cognito with
   `redirect_mismatch`.
2. Import the repo in Vercel with **Root Directory** `web`. `vercel.json` sets the rest.
3. Add the `VITE_` lines of `/rocktalk-api/web-settings` (the command under "Signing in" prints
   them) under Settings → Environment Variables, for Production and Preview. A build without
   them fails.
4. Add rocktalk.andrewkoure.com to the project. andrewkoure.com's DNS is on Vercel already.

Vercel then deploys each push that changes `web/` (`ignoreCommand`). `deploy.sh` keeps
uploading to S3 too, so rocktalk.gtfscast.com keeps working.

Limits:
- Preview deployments can't sign in. Their URLs change, and Cognito takes only exact callback
  URLs.
- API and tile bytes pass through Vercel and count against its bandwidth. Vercel doesn't cache
  them (`x-vercel-enable-rewrite-caching: 0`); CloudFront still caches the tiles.
- A deploy replaces the previous build's hashed files. A tab left open across a deploy can get a
  404 for the map's worker, unless Skew Protection (Pro plan) is on. `deploy.sh` keeps old files
  in S3, so CloudFront doesn't have this problem.

## How it talks to the API

- **`src/auth/session.ts`** holds the login: sign-in, sign-up, the callback, renewal and
  sign-out, with oidc-client-ts.
- **`src/api/client.ts`** sends the session's credentials.
  - After a 401 it renews the credentials once and retries.
  - If that fails, it ends the session, which sends you back to the landing page with the
    API's message.
- **`src/explore/tiles.ts`** reads the PMTiles archive with the same credentials, for when the
  API relays the tiles.
  - It also gets CloudFront signed cookies from `POST /api/session/tiles` (#184) when the API
    sets them. It renews them before they expire, and once more after a 403.
  - A 204 or 404 from that endpoint means the tiles need no cookies.
- **Citations.** Every map's data is shown with its title, authors, publisher, date and source
  page (#182).
