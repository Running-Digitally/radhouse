# Radhouse public site hosting

The December 2026 update adds a responsive product tour, setup guidance and
search discovery files. [Site documentation](README.md) covers the current
browser checks. The [release manifest](release-manifest.json) describes the
source files for this revision. Deployment receipts record the version
actually serving traffic.

The October releases are documented separately.

- [Browser controls](RELEASE-2026-10-08-BROWSER.md)
- [Workspace review](REVIEW-2026-10-08-WORKSPACE.md)
- [Workspace changes](RELEASE-2026-10-08-WORKSPACE.md)
- [Echo gallery](RELEASE-2026-10-09-ECHO.md)

## Hosting contract

| Concern | Value |
| --- | --- |
| Public URL | `https://radhouse.runningdigitally.com/` |
| Hosting | Cloudflare Workers Static Assets |
| Existing Worker | `radhouserunningdigitallycom` |
| Worker URL | `https://radhouserunningdigitallycom.connect-a95.workers.dev/` |
| Source root | `site/` |
| Build command | none |
| Upload root | contents of `site/public/`, with `index.html` at root |
| Access | public and unauthenticated |

The Worker name is corrected from this document's earlier proposed `radhouse`
name. The current name and endpoint are recorded in separately maintained private
deployment records. The Cloudflare dashboard was independently inspected on 6 October in the
owner's existing account. It names the same Worker and links its custom domain
to `radhouse.runningdigitally.com`. Its existing static-file uploader supplies
routine content releases.

Radhouse is independent of the `runningdigitally` Worker. It is not a Pages
project, an OpenAI Site or a homelab origin. Routine releases don't require
changes to DNS, access, bindings or any other Worker.

## Validate the artifact

There is no compilation. The deployable artifact includes HTML, CSS, JavaScript,
SVGs, WebP images, a PNG sharing card, MP4/WebM clips, search and discovery
files and the pinned, licensed PostHog SDK. Run the targeted checks
in [README.md](README.md), review desktop and narrow layouts and exercise
keyboard, reduced-motion, disclosures, error recovery and external links.
Serve with `python3 site/preview.py` to test the actual security headers.

Only the exact public hostname collects production analytics. A loopback
preview requires `?analytics=preview`; that parameter is removed from captured
URLs. The Worker endpoint does not collect production events. PostHog uses
https://posthog.sati.sh, Radhouse-specific browser persistence and production/
preview labels. See README for masking and collection details.

The prior claim of no third-party requests describes the old production page.
The refresh adds owner-approved public analytics and replay. `_headers` allows
scripts only from the site and connections only to the personal PostHog host;
there is no inline-script allowance. No application secrets, API credentials,
database, runtime variables or application server are needed.

## Release

1. Prepare the reviewed, merged commit with the Radhouse Cloudflare release
   helper. Check the exported files against the manifest and run the dry run.
2. Verify the existing production domain and run preflight. Record the
   active version for rollback and confirm that there are no bindings.
3. After release authorization, upload the frozen static assets as a Worker
   version and promote it on the existing Worker. Preserve nested directories,
   including `.well-known/`, and the `_headers` policy.
4. Verify every asset, response headers and a genuine 404 on both endpoints.
   Review any Cloudflare changes to the public robots response separately.
5. Exercise the public tour and installation answers, test anonymous links
   and repeat mobile and desktop Lighthouse checks. Access to private
   analytics or replay data requires separate authorization.

## Rollback

Keep the release receipt and previous deployment reference. If restoration
is authorized, confirm the affected version still serves traffic before
promoting the previous version. Recheck both endpoints and policy headers.
Keep the same custom domain, DNS, bindings and access.

## DNS cache troubleshooting

If an endpoint cannot resolve, compare public and local resolver answers before
changing anything. Negative resolver caches can persist after first attachment.
Don't create a local DNS override or alter the public route as a content-release
workaround. Any resolver or host action belongs to a separate diagnosed issue.
