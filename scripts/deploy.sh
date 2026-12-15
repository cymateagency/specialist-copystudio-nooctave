#!/usr/bin/env bash
# Deploy the current checkout to production: https://cymate-engine-no-octave.vercel.app (cymateios-projects, Pro).
# Uses this project's ids directly (never the GTM Terminal projects), whatever .vercel is linked to.
# Usage: bash scripts/deploy.sh
set -euo pipefail
cd "$(dirname "$0")/.."
VERCEL_ORG_ID=team_czAAADXbO2d8EE7wEskMoe5B VERCEL_PROJECT_ID=prj_VWmSCMlOqBwbHReD97HdvUOrY7FR \
  npx vercel deploy --prod --yes
