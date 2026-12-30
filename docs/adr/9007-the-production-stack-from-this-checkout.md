# 9007. The owner's instance runs the production stack, built from the checkout

- Status: Accepted
- Date: 2026-12-30
- Origin: the owner of this fork (luyzkk/securo)
- Extends: [0001](0001-record-architecture-decisions.md)

## Context

The instance in daily use ran `docker-compose.yml`, the development stack: Vite serving each source file on its own, both containers watching a folder mounted from Windows, and the API logging every query. A first visit to the transactions page asked for more than 240 files. With other projects running on the same machine it took from half a minute to minutes, and the containers used most of a processor while idle.

`docker-compose.prod.yml` has none of that, but it runs the images the original project publishes, which don't have this fork's changes.

## Decision

- **`docker-compose.build.yml` is an override that builds the production images from the checkout.** It sets `image` and `build`, and passes the few settings the development stack passes and the production one doesn't; everything else comes from `docker-compose.prod.yml`. The images are tagged `:local`, so they are never mistaken for the published ones or pulled over.
- **The project name and the volumes stay the same**, so switching between the two stacks keeps the data. Only one of them runs at a time.
- **An instance picks its stack in its own .env file** (`COMPOSE_FILE`, see `.env.example`), so `docker compose up -d --build` keeps being the command that updates it. The repository's default is still the development stack.
- **nginx compresses text answers** in `frontend/default.conf.template` and in the Helm chart's copy: scripts, styles, JSON and SVG over 1 KB. Event streams are not in the list, so the assistant's answer still arrives as it is written.

## Consequences

- A change to the code only shows on that instance after `docker compose up -d --build`. The development stack has the same project name, ports and volumes: started on the same machine without `-p <another name>` and other ports, it takes the instance's place and runs its migrations on the instance's data.
- The backend folder's own .env file isn't read there: the image leaves it out. Settings come from the one at the root, and only the variables the compose files list.
- The API's port is open to the machine itself only, as `docker-compose.prod.yml` does by default.
- The development stack always uses the database password `postgres`, whatever `POSTGRES_PASSWORD` says. An instance that sets it changes the password in the database before switching, as `.env.example` explains.
- Celery beat's schedule lives in its container, so an update restarts the periodic jobs' intervals. An instance updated more than once a day may skip that day's asset prices.
- The version shown is `local`, and no notice of a new release of the original project appears.
- The same two files run the instance on a server.

## Enforced by

- `.github/ci/test_nginx_conf.py` (compression, in both copies of the configuration)
- Nothing checks that `docker-compose.build.yml` names every service of the production stack that uses the published images.
