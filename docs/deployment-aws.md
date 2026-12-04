# Deploying on AWS

This is how the assistant runs on the public demos of
[cloud-native-eks-platform](https://d3ujivegzs1gn7.cloudfront.net) and
[cloud-resilience-laboratory](https://d20ioz705caon7.cloudfront.net): as one
more path of each site's own CloudFront distribution, backed by a single Lambda
function that serves both. Nothing runs, and nothing is billed, while nobody is
asking.

```
browser ── https://site.example ──► CloudFront distribution (the site's own)
                                      │
                    /*  ──────────────┼──► S3 (the static site, unchanged)
                                      │
                    /assistant/*  ────┴──► CloudFront function: writes the viewer's address
                                           └► Lambda function URL (IAM auth, signed by CloudFront)
                                                ├─ DynamoDB: budget, rate limit, answer cache
                                                ├─ Parameter Store: the model API key
                                                └─ Anthropic API
```

Why this shape:

- **Same origin.** The widget calls `/assistant` on the site's own domain, so
  the site's Content-Security-Policy stays at `connect-src 'self'` and there
  is no CORS exposure to configure.
- **No second distribution, no API Gateway, no container.** A function URL is
  free; the only path to it is through the sites' distributions, because the
  URL requires IAM authentication and only those distributions may sign
  requests. Calling the function URL directly returns 403. One function serves
  every site, and each project only answers to the origins listed for it, so
  one site cannot spend another's budget.
- **No embedding model in the package.** The deployed assistant searches with
  BM25 only. Evaluation run 7 measured it against the hybrid search on both
  datasets and found no difference (68 of 68 cases) once questions are
  translated to the documentation's language, so the package is 21 MB instead
  of several hundred and a cold start takes under two seconds.

## What it costs

The fixed cost is zero: Lambda, DynamoDB on demand, a standard Parameter Store
entry and a CloudFront function are all billed per use, and a portfolio site's
traffic sits inside their free allowances. What costs money is the model, and
that is capped three ways: each project's `daily_budget_usd` and
`daily_requests` (enforced with a conditional write, so parallel requests
cannot overshoot), the per-address rate limit, and the function's reserved
concurrency, which bounds how many questions can be in flight at all.

## Deploy

Requirements: Terraform 1.6 or later, AWS credentials in a named profile, and
this project installed with the `aws` extra (`pip install -e ".[aws,dense]"`).

**1. Allow the site's origin** in the project file, and index the repository:

```yaml
widget:
  allowed_origins:
    - https://site.example
```

```sh
rkp index my-project
```

**2. Build the package.** It bundles the application, its dependencies for
Lambda's platform, the listed projects and their current snapshots:

```sh
python infra/aws/build_lambda.py my-project
```

**3. Create the backend.** Copy `infra/aws/terraform.tfvars.example` to
`terraform.tfvars`, fill in the profile and the ids of the distributions that
will route to the assistant, then:

```sh
cd infra/aws
terraform init
terraform apply
```

This creates the function and its URL, the state table, the Parameter Store
entry (holding a placeholder), a CloudFront function and an origin access
control. Set `provider_name = "mock"` first if you want to test the whole path
before a model key exists.

**4. Route the path.** The distribution belongs to the site, so it is edited
in place, not imported: one origin and one cache behavior are added and the
previous configuration is saved under `infra/aws/backups/`.

```sh
python infra/aws/attach_cloudfront.py --profile my-profile --distribution-id E... \
    --origin-domain "$(terraform -chdir=infra/aws output -raw function_url_domain)" \
    --oac-id "$(terraform -chdir=infra/aws output -raw origin_access_control_id)" \
    --viewer-function-arn "$(terraform -chdir=infra/aws output -raw viewer_address_function_arn)"
```

`https://site.example/assistant/playground/my-project` now serves the widget
on a test page. `--detach` removes the route again.

The path gets the response headers policy of the site's default behavior. A
site that sets its security headers with a CloudFront function has none; give
it one with `--response-headers-policy-id`, for example AWS's managed
`SecurityHeadersPolicy`.

**5. Set the model key**, by hand, so it never passes through Terraform state
or a shell history file:

```sh
aws ssm put-parameter --profile my-profile --overwrite --type SecureString \
    --name /repository-knowledge-platform/anthropic-api-key \
    --value "$(read -rs -p 'API key: ' key && printf %s "$key")"
```

The function re-reads the parameter every five minutes, so a new or rotated
key takes effect without a deploy.

**6. Add the widget to the site's HTML:**

```html
<script src="/assistant/widget.js" defer></script>
<repo-assistant project="my-project" api="/assistant"></repo-assistant>
```

A site that publishes hashed, immutable assets can ship a copy of
`src/rkp/static/widget.js` as one of them instead of loading it from the
function; give the element the `api` attribute either way.

The site's Content-Security-Policy must allow `connect-src 'self'` (and
`script-src 'self'`). Check every place it is set: a policy can come from a
response header and from a `<meta http-equiv>` tag at the same time, and the
browser enforces both. The ECS demo set `connect-src 'none'` in both, so both
changed; its sandboxed diagram pages kept their stricter policy.

## Adding another site

Add its distribution to `cloudfront_distribution_ids`, its origin to the
project file, rebuild the package with every project, `terraform apply`, and
run step 4 against the new distribution. The function URL, the origin access
control and the CloudFront function are shared.

A site whose distribution is owned by an infrastructure tool (CloudFormation,
Terraform, CDK) keeps the route only until that tool next applies its own
definition, which does not have it. Either add the origin, the behavior and
the policy change to the site's own definition, or expect to repeat step 4
and step 6 after each release.

## Before the key is set

Until the parameter holds something that looks like a key, the project
endpoint reports `"available": false`, questions get a 503 before any budget
is reserved, and the widget does not show itself. So the route and the HTML
can go live first and the assistant appears when the key does. The function's
log says which case it is: `holds no usable key yet` or `cannot read the API
key parameter`.

## Updating

- **Documentation changed:** `rkp index`, rebuild the package, `terraform
  apply`. Cached answers belong to a snapshot and are not served for another.
- **Code changed:** rebuild and apply.
- **Roll back:** `attach_cloudfront.py --detach` takes the path off the
  distribution; `terraform destroy` removes everything else. The site itself
  is never part of either.

## What testing the deployment found

- **X-Forwarded-For cannot identify the visitor on this path.** A request sent
  through CloudFront with a forged `X-Forwarded-For` reached the function with
  the forged value where the real address should have been, so the per-address
  rate limit could be sidestepped by changing a header. CloudFront's own
  `CloudFront-Viewer-Address` header was not an option either: the managed
  policy that forwards it also forwards `Host`, which a function URL rejects,
  and a custom policy may not include `x-amz-content-sha256`, which signed
  POST requests need. The fix is a three-line CloudFront function that writes
  the address CloudFront saw into its own header, overwriting whatever the
  visitor sent, and `RKP_CLIENT_ADDRESS_HEADER` tells the API to use it.
  Afterwards, fourteen requests with a different forged address each were cut
  off at the limit of six per minute.
- **IPv6 visitors are limited by /64.** One subscriber controls a whole /64
  and can use a new address from it on every request.
- **POST needs a body hash.** CloudFront signs requests to the function URL
  but cannot hash a body it is still streaming, so the caller sends
  `x-amz-content-sha256`. The widget does; a POST without it gets a 403 from
  AWS before reaching the function.

Measured on the deployment (512 MB, arm64): cold start 1.7 s of
initialisation, about 150 MB of memory in use, 3-5 ms for a warm
project-information request, and with the live API 2.5-3.2 s for a first
answer and 0.3 s for a cached one. Those answer times come from a handful of
questions, English and Spanish, asked through each site and through the widget
in a browser; they are not a latency benchmark.

One thing that looked like a failure was not: a POST with a non-ASCII body,
sent from Git Bash on Windows with `curl -d`, got the 403 for a body hash that
does not match. The shell had re-encoded the argument, so the hash and the
body disagreed. The same body sent from a file, and the widget itself, work.
