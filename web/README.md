# RockTalk web app

The signed-in app for rocktalk.gtfscast.com (#191). It's a static build (Vite, React and
TypeScript) that calls the API under `/api` and reads the map tiles from `/tiles`, both on the
same origin. Everything except the landing page needs a login (#181).

| Page | Path | What it does |
|---|---|---|
| Landing | `/` | Sign in or create an account. The only public page. |
| Explore | `/explore` | The geologic map, ported from `rocktalk/api/static/map.html`. Draw a box to list the maps in it, search unit descriptions, or click a polygon for its unit and attributes. |
| Account | `/account` | Who you're signed in as. Plans, usage and API keys come with #189. |
| Callback | `/callback` | Where the identity provider sends you back after login. |

The report flow and "My reports" come with #185.

## Develop

Run the API on this machine (README, "API"), then:

```sh
cd web
npm install
npm run dev          # http://localhost:5173; /api and /tiles go to http://localhost:8000
```

`ROCKTALK_API_ORIGIN` points the dev server at another API.

**Signing in.** Set the variables in `.env.example`, in `.env.local` or the environment:

- **With login settings** (`VITE_AUTH_AUTHORITY` and `VITE_AUTH_CLIENT_ID`), the app signs in
  through the identity provider: OpenID Connect, authorization code flow with PKCE.
  - It sends the access token as `Authorization: Bearer`, and renews it with the refresh token
    before it expires.
  - With Cognito (#188), `http://localhost:5173/callback` must be in the user pool client's
    callback URLs (Terraform `auth_callback_urls`), and `http://localhost:5173/` in its logout
    URLs (`auth_logout_urls`).
- **Without them**, the landing page asks for an API key (`rocktalk/api_keys.py create`) and
  sends it as `X-API-Key`. This is for development only.

## Check

```sh
npm run api-types    # regenerate src/api/schema.d.ts after the API spec changes
npm run typecheck
npm test             # vitest
npm run build        # dist/
```

CI (`.github/workflows/web.yml`) runs all four, and fails if `src/api/schema.d.ts` is out of date
with `docs/openapi.json`.

## How it talks to the API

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
