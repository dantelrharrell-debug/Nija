# GuardDog individual findings (2026-12-05)

Status: review evidence for the owner and an independent reviewer. `scripts/check_guarddog_report.py`
is unchanged and consumes no exception list; all four package scans keep failing until exact rows
are approved. No rule is disabled.

## Sources

| Artifact (run 47516165951 at `2d207718b`) | ID | ZIP SHA-256 |
|---|---|---|
| guarddog-report-requirements.txt | 15931557096 | `085fade3b9ad2aa2410ede675c88711daa481f1cf454d00b9d56cd24f40145e1` |
| guarddog-report-requirements-billing.txt | 15931821720 | `a6ef291105c47e4b9d6cb8de2ed16225b5b73cb05643e949b882e8049261f3a4` |
| guarddog-report-requirements-member-broker.txt | 15932175383 | `bdc63cea7a1324d4bf8f0652a4e9d232754417b82a74cffdac4a315b84bf79f8` |
| exact-linux-guarddog-evidence | 15931466596 | `d6fd1e4422db319a1916b4768ac2179563dcd56f4d4fedc401d002994e5b779d` |

## Method and limits

- 208 unique findings: package, version, scanned dist, rule, file:line. Each section below quotes the
  matched text and up to four lines of the code context GuardDog recorded.
- `pypi verify` often scanned a non-Linux dist (for example a cp310 macOS wheel). For every finding the
  scanned dist and the **installed Linux wheel** named in `trading-pip-install-artifacts.json` (image
  `sha256:9b53ad1f87eb6f355e12a91fe7aa2298e998501b934d65500b2c6b1dfe37c3d0`) were downloaded from
  PyPI over HTTPS, checked against PyPI's published SHA-256, and the flagged line compared: 207 of 207
  located findings are byte-identical at that line in the installed wheel (setuptools `bundled_binary`
  has no line).
- Provenance: PyPI's integrity API (PEP 740) was queried for each installed file. 20 of 61 installed
  files carry a Trusted Publishing attestation (publisher shown); 41 have none. No attestation means
  PyPI holds no signed build provenance; it is not evidence of tampering, and it is not provenance.
- Justifications are Devin's per-finding reading of the quoted context. They are not an independent
  review. `requirements-notebooks.txt` is excluded and stays red: `rfc3986-validator 0.1.1` carries
  `potentially_compromised_email_domain` (maintainer domain re-registered after the last release).

## Installed wheels and provenance

| Package | Version | Installed file | SHA-256 | PyPI provenance |
|---|---|---|---|---|
| alembic | 1.13.1 | `alembic-1.13.1-py3-none-any.whl` | `2edcc97bed0bd3272611ce3a98d98279e9c209e7186e43e75bbb1b2bdfdbcc43` | no_attestation(http 404) |
| anyio | 4.14.2 | `anyio-4.14.2-py3-none-any.whl` | `9f505dda5ac9f0c8309b5e8bd445a8c2bf7246f3ce950121e45ea15bc41d1494` | attested GitHub:agronholm/anyio:publish.yml |
| argon2-cffi-bindings | 25.1.0 | `argon2_cffi_bindings-25.1.0-cp39-abi3-manylinux_2_26_x86_64.manylinux_2_28_x86_64.whl` | `d3e924cfc503018a714f94a49a149fdc0b644eaead5d1f089330399134fa028a` | no_attestation(http 404) |
| beautifulsoup4 | 4.14.2 | `beautifulsoup4-4.14.2-py3-none-any.whl` | `5ef6fa3a8cbece8488d66985560f97ed091e22bbc4e9c2338508a9d5de6d4515` | no_attestation(http 404) |
| boto3 | 1.34.162 | `boto3-1.34.162-py3-none-any.whl` | `d6f6096bdab35a0c0deff469563b87d184a28df7689790f7fe7be98502b7c590` | no_attestation(http 404) |
| botocore | 1.34.162 | `botocore-1.34.162-py3-none-any.whl` | `2d918b02db88d27a75b48275e6fb2506e9adaaddbec1ffa6a8a0898b34e769be` | no_attestation(http 404) |
| cffi | 2.0.0 | `cffi-2.0.0-cp311-cp311-manylinux2014_x86_64.manylinux_2_17_x86_64.whl` | `8941aaadaf67246224cee8c3803777eed332a19d909b47e29c9842ef1e79ac26` | no_attestation(http 404) |
| charset-normalizer | 3.4.4 | `charset_normalizer-3.4.4-cp311-cp311-manylinux2014_x86_64.manylinux_2_17_x86_64.manylinux_2_28_x86_64.whl` | `840c25fb618a231545cbab0564a799f101b63b9901f2569faecd6b222ac72381` | attested GitHub:jawah/charset_normalizer:cd.yml |
| click | 8.3.1 | `click-8.3.1-py3-none-any.whl` | `981153a64e25f12d547d3426c367a4857371575ee7ad18df2a6183ab0545b2a6` | attested GitHub:pallets/click:publish.yaml |
| coinbase | 2.1.0 | `coinbase-2.1.0.tar.gz` | `65ced674f3ecc0b51db1fdad83d7574c35fb82787ebae81479dc7fb6f40fdb54` | no_attestation(http 404) |
| email-validator | 2.3.0 | `email_validator-2.3.0-py3-none-any.whl` | `80f13f623413e6b197ae73bb10bf4eb0908faf509ad8362c5edeb0be7fd450b4` | no_attestation(http 404) |
| fastapi | 0.135.0 | `fastapi-0.135.0-py3-none-any.whl` | `31e2ddc78d6406c6f7d5d7b9996a057985e2600fbe7e9ba6ace8205d48dff688` | no_attestation(http 404) |
| flask | 3.1.3 | `flask-3.1.3-py3-none-any.whl` | `f4bcbefc124291925f1a26446da31a5178f9483862233b23c0c96a20701f670c` | attested GitHub:pallets/flask:publish.yaml |
| google-api-python-client | 2.116.0 | `google_api_python_client-2.116.0-py2.py3-none-any.whl` | `846e44417c6b7385fa5f5a46cb6b9d23327754c560830245ee53a577c5e44cec` | no_attestation(http 404) |
| google-auth | 2.27.0 | `google_auth-2.27.0-py2.py3-none-any.whl` | `8e4bad367015430ff253fe49d500fdc3396c1a434db5740828c728e45bcce245` | no_attestation(http 404) |
| gunicorn | 23.0.0 | `gunicorn-23.0.0-py3-none-any.whl` | `ec400d38950de4dfd418cff8328b2c8faed0edb0d517d3394e457c317908ca4d` | no_attestation(http 404) |
| httpcore | 1.0.9 | `httpcore-1.0.9-py3-none-any.whl` | `2d400746a40668fc9dec9810239072b40b4484b640a8c38fd654a024c7a1bf55` | no_attestation(http 404) |
| httpx | 0.28.1 | `httpx-0.28.1-py3-none-any.whl` | `d909fcccc110f8c7faf814ca82a9a4d816bc5a6dbfea25d6591d6985b8ba59ad` | no_attestation(http 404) |
| hvac | 2.4.0 | `hvac-2.4.0-py3-none-any.whl` | `008db5efd8c2f77bd37d2368ea5f713edceae1c65f11fd608393179478649e0f` | attested GitHub:hvac/hvac:release.yml |
| idna | 3.20 | `idna-3.20-py3-none-any.whl` | `ab7ae7122974553370f0bdb919e1a960b2cd1bc1ef0276416d896db81c14582c` | attested GitHub:kjd/idna:deploy.yml |
| itsdangerous | 2.2.0 | `itsdangerous-2.2.0-py3-none-any.whl` | `c6242fc49e35958c8b15141343aa660db5fc54d4f13a1db01a3f5891b98700ef` | no_attestation(http 404) |
| jinja2 | 3.1.6 | `jinja2-3.1.6-py3-none-any.whl` | `85ece4451f492d0c13c5dd7c13a64681a86afae63a5f347908daf103ce6d2f67` | attested GitHub:pallets/jinja:publish.yaml |
| joblib | 1.3.2 | `joblib-1.3.2-py3-none-any.whl` | `ef4331c65f239985f3f2220ecc87db222f08fd22097a3dd5698f693875f8cbb9` | no_attestation(http 404) |
| jsonpointer | 3.0.0 | `jsonpointer-3.0.0-py2.py3-none-any.whl` | `13e088adc14fca8b6aa8177c044e12701e6ad4b28ff10e65f2267a90109c9942` | no_attestation(http 404) |
| jsonschema | 4.25.1 | `jsonschema-4.25.1-py3-none-any.whl` | `3fba0169e345c7175110351d456342c364814cfcf3b964ba4587f22915230a63` | attested GitHub:python-jsonschema/jsonschema:ci.yml |
| jsonschema-specifications | 2025.9.1 | `jsonschema_specifications-2025.9.1-py3-none-any.whl` | `98802fee3a11ee76ecaca44429fda8a41bff98b00a0f2838151b113f210cc6fe` | attested GitHub:python-jsonschema/jsonschema-specifications:ci.yml |
| krakenex | 2.2.2 | `krakenex-2.2.2.tar.gz` | `3f7553c3295ce03c79a47701f3949066a64ab5d8656f9e97d13cf6bf22eacf7a` | no_attestation(http 404) |
| loguru | 0.7.3 | `loguru-0.7.3-py3-none-any.whl` | `31a33c10c8e1e10422bfd431aeb5d351c7cf7fa671e3c4df004162264b28220c` | attested GitHub:Delgan/loguru:packaging.yml |
| numpy | 1.26.3 | `numpy-1.26.3-cp311-cp311-manylinux_2_17_x86_64.manylinux2014_x86_64.whl` | `f25e2811a9c932e43943a2615e65fc487a0b6b49218899e62e426e7f0a57eeda` | no_attestation(http 404) |
| packaging | 25.0 | `packaging-25.0-py3-none-any.whl` | `29572ef2b1f17581046b3a2227d5c611fb25ec70ca1ba8554b24b0e69331a484` | no_attestation(http 404) |
| pandas | 2.1.1 | `pandas-2.1.1-cp311-cp311-manylinux_2_17_x86_64.manylinux2014_x86_64.whl` | `dc3657869c7902810f32bd072f0740487f9e030c1a3ab03e0af093db35a9d14e` | no_attestation(http 404) |
| prometheus-client | 0.23.1 | `prometheus_client-0.23.1-py3-none-any.whl` | `dd1913e6e76b59cfe44e7a4b83e01afc9873c1bdfd2ed8739f1e76aeca115f99` | no_attestation(http 404) |
| psutil | 7.1.3 | `psutil-7.1.3-cp36-abi3-manylinux2010_x86_64.manylinux_2_12_x86_64.manylinux_2_28_x86_64.whl` | `3bb428f9f05c1225a558f53e30ccbad9930b11c3fc206836242de1091d3e7dd3` | no_attestation(http 404) |
| pycparser | 2.23 | `pycparser-2.23-py3-none-any.whl` | `e5c6e8d3fbad53479cab09ac03729e0a9faf2bee3db8208a550daf5af81a5934` | no_attestation(http 404) |
| pycryptodome | 3.23.0 | `pycryptodome-3.23.0-cp37-abi3-manylinux_2_17_x86_64.manylinux2014_x86_64.whl` | `c8987bd3307a39bc03df5c8e0e3d8be0c4c3518b7f044b0f4c15d1aa78f52575` | no_attestation(http 404) |
| pydantic | 2.7.0 | `pydantic-2.7.0-py3-none-any.whl` | `9dee74a271705f14f9a1567671d144a851c675b072736f0a7b2608fd9e495352` | no_attestation(http 404) |
| pyjwt | 2.15.1 | `pyjwt-2.15.1-py3-none-any.whl` | `42d59d631f7768a1028a64c7ff581a9bf7519804daf91fc5b6c56e30eec5e193` | attested GitHub:jpadilla/pyjwt:pypi-package.yml |
| pykrakenapi | 0.3.2 | `pykrakenapi-0.3.2.tar.gz` | `2b5eca65397902769a2b9a95c549d0a061f1cd6ce0e012e034b719a805f7c5b6` | no_attestation(http 404) |
| python-binance | 1.0.21 | `python_binance-1.0.21-py2.py3-none-any.whl` | `007f4f634c29ba63d61762e0af1a39cdf36062d4a0f231854ea3cb2cc233248d` | no_attestation(http 404) |
| python-dateutil | 2.9.0.post0 | `python_dateutil-2.9.0.post0-py2.py3-none-any.whl` | `a8b2bc7bffae282281c8140a97d3aa9c14da0b136dfe83f850eea9a5f7470427` | no_attestation(http 404) |
| python-dotenv | 1.2.2 | `python_dotenv-1.2.2-py3-none-any.whl` | `1d8214789a24de455a8b8bd8ae6fe3c6b69a5e3d64aa8a8e5d68e694bbcb285a` | attested GitHub:theskumar/python-dotenv:release.yml |
| pytz | 2025.2 | `pytz-2025.2-py2.py3-none-any.whl` | `5ddf76296dd8c44c26eb8f4b6f35488f3ccbf6fbbd7adee0b7262d43f0ec2f00` | attested GitHub:stub42/pytz:publish.yml |
| pyyaml | 6.0.3 | `pyyaml-6.0.3-cp311-cp311-manylinux2014_x86_64.manylinux_2_17_x86_64.manylinux_2_28_x86_64.whl` | `b8bb0864c5a28024fac8a632c443c87c5aa6f215c0b126c449ae1a150412f31d` | no_attestation(http 404) |
| qrcode | 8.2 | `qrcode-8.2-py3-none-any.whl` | `16e64e0716c14960108e85d853062c9e8bba5ca8252c0b4d0231b9df4060ff4f` | no_attestation(http 404) |
| redis | 5.0.1 | `redis-5.0.1-py3-none-any.whl` | `ed4802971884ae19d640775ba3b03aa2e7bd5e8fb8dfaed2decce4d0fc48391f` | no_attestation(http 404) |
| referencing | 0.37.0 | `referencing-0.37.0-py3-none-any.whl` | `381329a9f99628c9069361716891d34ad94af76e461dcb0335825aecc7692231` | attested GitHub:python-jsonschema/referencing:ci.yml |
| requests | 2.33.0 | `requests-2.33.0-py3-none-any.whl` | `3324635456fa185245e24865e810cecec7b4caf933d7eb133dcde67d48cee69b` | attested GitHub:psf/requests:publish.yml |
| scikit-learn | 1.5.2 | `scikit_learn-1.5.2-cp311-cp311-manylinux_2_17_x86_64.manylinux2014_x86_64.whl` | `f8b0ccd4a902836493e026c03256e8b206656f91fbcc4fde28c57a5b752561f1` | no_attestation(http 404) |
| setuptools | 84.1.0 | `setuptools-84.1.0-py3-none-any.whl` | `5231689c6ac8156cd155cfb98c3fd6fb252c3e7e9bd3d78b64d3c55f132624c9` | no_attestation(http 404) |
| six | 1.17.0 | `six-1.17.0-py2.py3-none-any.whl` | `4721f391ed90541fddacab5acf947aa0d3dc7d27b2e1e8eda2be8970586c3274` | no_attestation(http 404) |
| sqlalchemy | 2.0.58 | `sqlalchemy-2.0.58-cp311-cp311-manylinux2014_x86_64.manylinux_2_17_x86_64.manylinux_2_28_x86_64.whl` | `3be707b48a7aa68f987ed82b219dff32de67677402a0c05356a631ec0ed86e4d` | attested GitHub:sqlalchemy/sqlalchemy:create-wheels.yaml |
| starlette | 1.3.1 | `starlette-1.3.1-py3-none-any.whl` | `c7372aae11c3c3f26a42df7bd626cec2f47d03483d261d369516a615a53714c6` | attested GitHub:Kludex/starlette:publish.yml |
| stripe | 7.11.0 | `stripe-7.11.0-py2.py3-none-any.whl` | `400a6c76497c19fa58ac295ba3d37f6e03bbefa7fd97bdbaa75a092f0e013d50` | no_attestation(http 404) |
| typing-extensions | 4.15.0 | `typing_extensions-4.15.0-py3-none-any.whl` | `f0fa19c6845758ab08074a0cfa8b7aecb71c999ca73d62883bc25cc018c4e548` | attested GitHub:python/typing_extensions:publish.yml |
| urllib3 | 2.8.0 | `urllib3-2.8.0-py3-none-any.whl` | `0cf3cae568d36aa9576b28dfb35f11328f1cb974ca7647d9475ebb86c75ac6e3` | attested GitHub:urllib3/urllib3:publish.yml |
| uvicorn | 0.27.1 | `uvicorn-0.27.1-py3-none-any.whl` | `5c89da2f3895767472a35556e539fd59f7edbe9b1e9c0e1c99eebeadc61838e4` | no_attestation(http 404) |
| wcwidth | 0.2.14 | `wcwidth-0.2.14-py2.py3-none-any.whl` | `a7bb560c8aee30f9957e5f9895805edd20602f2d7f720186dfd906e82b4982e1` | no_attestation(http 404) |
| websocket-client | 1.9.0 | `websocket_client-1.9.0-py3-none-any.whl` | `af248a825037ef591efbf6ed20cc5faa03d3b47b9e5a2230a529eeee1c1fc3ef` | no_attestation(http 404) |
| websockets | 13.1 | `websockets-13.1-cp311-cp311-manylinux_2_5_x86_64.manylinux1_x86_64.manylinux_2_17_x86_64.manylinux2014_x86_64.whl` | `87c6e35319b46b99e168eb98472d6c7d8634ee37750d7693656dc766395df096` | no_attestation(http 404) |
| werkzeug | 3.1.9 | `werkzeug-3.1.9-py3-none-any.whl` | `6392e50c78460ba618e5b21f08a71f59c99ce99cdc6cf6e3dd7e6ccca8754fab` | attested GitHub:pallets/werkzeug:publish.yaml |
| xgboost | 2.0.3 | `xgboost-2.0.3-py3-none-manylinux2014_x86_64.whl` | `30bd5f789fad467fd49e04e5d19e04238b931682c3951a514da5c2410b3bf59c` | no_attestation(http 404) |

## Findings

### 1. alembic 1.13.1 · `threat-filesystem-read`

- File:line: `alembic/templates/multidb/env.py:20`
- Scanned dist: `alembic-1.13.1-py3-none-any.whl` (`2edcc97bed0bd3272611ce3a98d98279e9c209e7186e43e75bbb1b2bdfdbcc43`)
- Installed wheel: `alembic-1.13.1-py3-none-any.whl` (`2edcc97bed0bd3272611ce3a98d98279e9c209e7186e43e75bbb1b2bdfdbcc43`); line identical: same
- Match: `"alembic.env"`
- Justification: Template env.py logger name 'alembic.env'; not a .env read.

```text
    fileConfig(config.config_file_name)
logger = logging.getLogger("alembic.env")

# gather section names referring to different
```

### 2. botocore 1.34.162 · `threat-filesystem-read`

- File:line: `botocore/configprovider.py:65`
- Scanned dist: `botocore-1.34.162-py3-none-any.whl` (`2d918b02db88d27a75b48275e6fb2506e9adaaddbec1ffa6a8a0898b34e769be`)
- Installed wheel: `botocore-1.34.162-py3-none-any.whl` (`2d918b02db88d27a75b48275e6fb2506e9adaaddbec1ffa6a8a0898b34e769be`); line identical: same
- Match: `.aws/credentials`
- Justification: Documented AWS shared-credentials file default path for the SDK credential chain.

```text
        'AWS_SHARED_CREDENTIALS_FILE',
        '~/.aws/credentials',
        None,
    ),
```

### 3. flask 3.1.3 · `threat-filesystem-read`

- File:line: `flask/cli.py:743`
- Scanned dist: `flask-3.1.3-py3-none-any.whl` (`f4bcbefc124291925f1a26446da31a5178f9483862233b23c0c96a20701f670c`)
- Installed wheel: `flask-3.1.3-py3-none-any.whl` (`f4bcbefc124291925f1a26446da31a5178f9483862233b23c0c96a20701f670c`); line identical: same
- Match: `".env"`
- Justification: flask/cli.py:743 is inside `load_dotenv()`'s `except ImportError` branch: `os.path.isfile(".env")` only decides whether to print an install tip; nothing is read. Only reached through the Flask CLI, which no NIJA Dockerfile, start script or Render config invokes (no `flask run`/`FLASK_APP`).

```text
    except ImportError:
        if path or os.path.isfile(".env") or os.path.isfile(".flaskenv"):
            click.secho(
                " * Tip: There are .env files present. Install python-dotenv"
```

### 4. flask 3.1.3 · `threat-filesystem-read`

- File:line: `flask/cli.py:756`
- Scanned dist: `flask-3.1.3-py3-none-any.whl` (`f4bcbefc124291925f1a26446da31a5178f9483862233b23c0c96a20701f670c`)
- Installed wheel: `flask-3.1.3-py3-none-any.whl` (`f4bcbefc124291925f1a26446da31a5178f9483862233b23c0c96a20701f670c`); line identical: same
- Match: `".env"`
- Justification: flask/cli.py:756 iterates the literal names (".flaskenv", ".env") and calls `dotenv.find_dotenv(..., usecwd=True)` from the Flask CLI loader; it reads a project .env only when `flask` CLI runs, which NIJA never does in its images. Distinct from row 3 (search loop vs. missing-dotenv tip).

```text
    if load_defaults:
        for default_name in (".flaskenv", ".env"):
            if not (default_path := dotenv.find_dotenv(default_name, usecwd=True)):
                continue
```

### 5. hvac 2.4.0 · `threat-runtime-environment-read`

- File:line: `hvac/utils.py:364`
- Scanned dist: `hvac-2.4.0-py3-none-any.whl` (`008db5efd8c2f77bd37d2368ea5f713edceae1c65f11fd608393179478649e0f`)
- Installed wheel: `hvac-2.4.0-py3-none-any.whl` (`008db5efd8c2f77bd37d2368ea5f713edceae1c65f11fd608393179478649e0f`); line identical: same
- Match: `os.getenv("VAULT_TOKEN`
- Justification: Vault client reads VAULT_TOKEN, its documented auth input.

```text
    """
    token = os.getenv("VAULT_TOKEN")
    if not token:
        token_file_path = os.path.expanduser("~/.vault-token")
```

### 6. idna 3.20 · `threat-runtime-obfuscation-unicode`

- File:line: `idna/uts46data.py:12139`
- Scanned dist: `idna-3.20-py3-none-any.whl` (`ab7ae7122974553370f0bdb919e1a960b2cd1bc1ef0276416d896db81c14582c`)
- Installed wheel: `idna-3.20-py3-none-any.whl` (`ab7ae7122974553370f0bdb919e1a960b2cd1bc1ef0276416d896db81c14582c`); line identical: same
- Match: `kω`
- Justification: UTS-46 mapping data table containing Unicode unit symbols.

```text
    "mw",
    "kω",
    "mω",
    None,
```

### 7. numpy 1.26.3 · `threat-filesystem-read`

- File:line: `numpy/lib/tests/test__datasource.py:43`
- Scanned dist: `numpy-1.26.3-cp310-cp310-macosx_10_9_x86_64.whl` (`806dd64230dbbfaca8a27faa64e2f414bf1c6622ab78cc4264f7f5f028fee3bf`)
- Installed wheel: `numpy-1.26.3-cp311-cp311-manylinux_2_17_x86_64.manylinux2014_x86_64.whl` (`f25e2811a9c932e43943a2615e65fc487a0b6b49218899e62e426e7f0a57eeda`); line identical: same
- Match: `/etc/shadow`
- Justification: Test fixture listing /etc/shadow as a malicious path that must be rejected.

```text
malicious_files = ['/etc/shadow', '../../shadow',
                   '..\\system.dat', 'c:\\windows\\system.dat']
```

### 8. numpy 1.26.3 · `threat-runtime-obfuscation-unicode`

- File:line: `numpy/core/multiarray.pyi:96`
- Scanned dist: `numpy-1.26.3-cp310-cp310-macosx_10_9_x86_64.whl` (`806dd64230dbbfaca8a27faa64e2f414bf1c6622ab78cc4264f7f5f028fee3bf`)
- Installed wheel: `numpy-1.26.3-cp311-cp311-manylinux_2_17_x86_64.manylinux2014_x86_64.whl` (`f25e2811a9c932e43943a2615e65fc487a0b6b49218899e62e426e7f0a57eeda`); line identical: same
- Match: `μs`
- Justification: Type stub listing the micro-second unit string.

```text
    "ms",
    "us", "μs",
    "ns",
    "ps",
```

### 9. pandas 2.1.1 · `threat-process-download-exec`

- File:line: `pandas/io/clipboard/__init__.py:111`
- Scanned dist: `pandas-2.1.1-cp310-cp310-macosx_10_9_x86_64.whl` (`58d997dbee0d4b64f3cb881a24f918b5f25dd64ddf31f467bb9b67ae4c63a1e4`)
- Installed wheel: `pandas-2.1.1-cp311-cp311-manylinux_2_17_x86_64.manylinux2014_x86_64.whl` (`dc3657869c7902810f32bd072f0740487f9e030c1a3ab03e0af093db35a9d14e`); line identical: same
- Match: `subprocess.Popen(`
- Justification: pandas/io/clipboard/__init__.py:111 `copy_osx_pbcopy` pipes text into the fixed macOS `pbcopy` binary; no URL, no download, no shell. Reached only via `DataFrame.to_clipboard()`; NIJA has 0 non-test call sites of `to_clipboard`/`read_clipboard`.

```text
        text = _stringifyText(text)  # Converts non-str values to str.
        with subprocess.Popen(
            ["pbcopy", "w"], stdin=subprocess.PIPE, close_fds=True
        ) as p:
```

### 10. pandas 2.1.1 · `threat-process-download-exec`

- File:line: `pandas/io/clipboard/__init__.py:495`
- Scanned dist: `pandas-2.1.1-cp310-cp310-macosx_10_9_x86_64.whl` (`58d997dbee0d4b64f3cb881a24f918b5f25dd64ddf31f467bb9b67ae4c63a1e4`)
- Installed wheel: `pandas-2.1.1-cp311-cp311-manylinux_2_17_x86_64.manylinux2014_x86_64.whl` (`dc3657869c7902810f32bd072f0740487f9e030c1a3ab03e0af093db35a9d14e`); line identical: same
- Match: `subprocess.Popen(             ["powershell`
- Justification: pandas/io/clipboard/__init__.py:495 `paste_wsl` runs the fixed argv `["powershell.exe","-command","Get-Clipboard"]` on WSL only; reads clipboard text, downloads nothing. Not reachable in Linux containers and NIJA never calls `read_clipboard`.

```text
    def paste_wsl():
        with subprocess.Popen(
            ["powershell.exe", "-command", "Get-Clipboard"],
            stdout=subprocess.PIPE,
```

### 11. pandas 2.1.1 · `threat-process-download-exec`

- File:line: `pandas/io/clipboard/__init__.py:91`
- Scanned dist: `pandas-2.1.1-cp310-cp310-macosx_10_9_x86_64.whl` (`58d997dbee0d4b64f3cb881a24f918b5f25dd64ddf31f467bb9b67ae4c63a1e4`)
- Installed wheel: `pandas-2.1.1-cp311-cp311-manylinux_2_17_x86_64.manylinux2014_x86_64.whl` (`dc3657869c7902810f32bd072f0740487f9e030c1a3ab03e0af093db35a9d14e`); line identical: same
- Match: `subprocess.call(`
- Justification: pandas/io/clipboard/__init__.py:91 `_executable_exists` runs `[WHICH_CMD, name]` (a list argv, no shell) to probe for clipboard tools; output is discarded. Executed only when the clipboard backend initialises, which NIJA never triggers.

```text
    return (
        subprocess.call(
            [WHICH_CMD, name], stdout=subprocess.PIPE, stderr=subprocess.PIPE
        )
```

### 12. pandas 2.1.1 · `threat-process-spawn-silent`

- File:line: `pandas/tests/io/conftest.py:112`
- Scanned dist: `pandas-2.1.1-cp310-cp310-macosx_10_9_x86_64.whl` (`58d997dbee0d4b64f3cb881a24f918b5f25dd64ddf31f467bb9b67ae4c63a1e4`)
- Installed wheel: `pandas-2.1.1-cp311-cp311-manylinux_2_17_x86_64.manylinux2014_x86_64.whl` (`dc3657869c7902810f32bd072f0740487f9e030c1a3ab03e0af093db35a9d14e`); line identical: same
- Match: `stdout=subprocess.DEVNULL`
- Justification: pandas/tests/io/conftest.py:112 sets `stdout=subprocess.DEVNULL` for pandas' own test fixture that starts `moto_server s3` locally; file ships in the wheel's test package and is not imported by NIJA (0 references to `moto_server` or `pandas.tests`).

```text
            shlex.split(f"moto_server s3 -p {endpoint_port}"),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        ) as proc:
```

### 13. pandas 2.1.1 · `threat-process-spawn-silent`

- File:line: `pandas/tests/io/conftest.py:113`
- Scanned dist: `pandas-2.1.1-cp310-cp310-macosx_10_9_x86_64.whl` (`58d997dbee0d4b64f3cb881a24f918b5f25dd64ddf31f467bb9b67ae4c63a1e4`)
- Installed wheel: `pandas-2.1.1-cp311-cp311-manylinux_2_17_x86_64.manylinux2014_x86_64.whl` (`dc3657869c7902810f32bd072f0740487f9e030c1a3ab03e0af093db35a9d14e`); line identical: same
- Match: `stderr=subprocess.DEVNULL`
- Justification: pandas/tests/io/conftest.py:113 is the `stderr=subprocess.DEVNULL` argument of the same moto test fixture as row 12 (separate GuardDog match on the adjacent line); test-only, never imported by NIJA.

```text
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        ) as proc:
            timeout = 5
```

### 14. pandas 2.1.1 · `threat-runtime-obfuscation-unicode`

- File:line: `pandas/tests/computation/test_eval.py:1851`
- Scanned dist: `pandas-2.1.1-cp310-cp310-macosx_10_9_x86_64.whl` (`58d997dbee0d4b64f3cb881a24f918b5f25dd64ddf31f467bb9b67ae4c63a1e4`)
- Installed wheel: `pandas-2.1.1-cp311-cp311-manylinux_2_17_x86_64.manylinux2014_x86_64.whl` (`dc3657869c7902810f32bd072f0740487f9e030c1a3ab03e0af093db35a9d14e`); line identical: same
- Match: `μF`
- Justification: Test parameter with degree and micro-farad symbols.

```text
@pytest.mark.parametrize("column", ["Temp(°C)", "Capacitance(μF)"])
def test_query_token(engine, column):
    # See: https://github.com/pandas-dev/pandas/pull/42826
```

### 15. psutil 7.1.3 · `threat-process-memory`

- File:line: `psutil/__init__.py:1050`
- Scanned dist: `psutil-7.1.3-cp313-cp313t-macosx_10_13_x86_64.whl` (`0005da714eee687b4b8decd3d6cc7c6db36215c9e74e5ad2264b90c3df7d92dc`)
- Installed wheel: `psutil-7.1.3-cp36-abi3-manylinux2010_x86_64.manylinux_2_12_x86_64.manylinux_2_28_x86_64.whl` (`3bb428f9f05c1225a558f53e30ccbad9930b11c3fc206836242de1091d3e7dd3`); line identical: same
- Match: `psutil.Process(`
- Justification: psutil/__init__.py:1050 is a doctest example (`>>> p = psutil.Process(os.getpid())`) in the `cpu_percent` docstring, inspecting the caller's own process; text, not executed code.

```text
          >>> import psutil
          >>> p = psutil.Process(os.getpid())
          >>> # blocking
          >>> p.cpu_percent(interval=1)
```

### 16. psutil 7.1.3 · `threat-process-memory`

- File:line: `psutil/__init__.py:1204`
- Scanned dist: `psutil-7.1.3-cp313-cp313t-macosx_10_13_x86_64.whl` (`0005da714eee687b4b8decd3d6cc7c6db36215c9e74e5ad2264b90c3df7d92dc`)
- Installed wheel: `psutil-7.1.3-cp36-abi3-manylinux2010_x86_64.manylinux_2_12_x86_64.manylinux_2_28_x86_64.whl` (`3bb428f9f05c1225a558f53e30ccbad9930b11c3fc206836242de1091d3e7dd3`); line identical: same
- Match: `.memory_maps()`
- Justification: psutil/__init__.py:1204 `Process.memory_maps()` returns the target process's mapped regions (Linux /proc/<pid>/smaps) to the caller; read-only, no memory write or injection. NIJA has no `memory_maps` call site.

```text
            """
            it = self._proc.memory_maps()
            if grouped:
                d = {}
```

### 17. psutil 7.1.3 · `threat-process-memory`

- File:line: `psutil/__init__.py:943`
- Scanned dist: `psutil-7.1.3-cp313-cp313t-macosx_10_13_x86_64.whl` (`0005da714eee687b4b8decd3d6cc7c6db36215c9e74e5ad2264b90c3df7d92dc`)
- Installed wheel: `psutil-7.1.3-cp36-abi3-manylinux2010_x86_64.manylinux_2_12_x86_64.manylinux_2_28_x86_64.whl` (`3bb428f9f05c1225a558f53e30ccbad9930b11c3fc206836242de1091d3e7dd3`); line identical: same
- Match: `reads opened by process`
- Justification: psutil/__init__.py:943 matched the docstring phrase "threads opened by process" of `Process.threads()`; documentation text only (rule matched 'reads opened by process').

```text
        def threads(self):
            """Return threads opened by process as a list of
            (id, user_time, system_time) namedtuples representing
            thread id and thread CPU times (user/system).
```

### 18. psutil 7.1.3 · `threat-runtime-enumeration`

- File:line: `psutil/__init__.py:1476`
- Scanned dist: `psutil-7.1.3-cp313-cp313t-macosx_10_13_x86_64.whl` (`0005da714eee687b4b8decd3d6cc7c6db36215c9e74e5ad2264b90c3df7d92dc`)
- Installed wheel: `psutil-7.1.3-cp36-abi3-manylinux2010_x86_64.manylinux_2_12_x86_64.manylinux_2_28_x86_64.whl` (`3bb428f9f05c1225a558f53e30ccbad9930b11c3fc206836242de1091d3e7dd3`); line identical: same
- Match: `psutil.pids()`
- Justification: psutil/__init__.py:1476 is the `pid_exists` docstring mentioning `psutil.pids()`; documentation text only.

```text
    """Return True if given PID exists in the current process list.
    This is faster than doing "pid in psutil.pids()" and
    should be preferred.
    """
```

### 19. psutil 7.1.3 · `threat-runtime-enumeration`

- File:line: `psutil/tests/__init__.py:1065`
- Scanned dist: `psutil-7.1.3-cp313-cp313t-macosx_10_13_x86_64.whl` (`0005da714eee687b4b8decd3d6cc7c6db36215c9e74e5ad2264b90c3df7d92dc`)
- Installed wheel: `psutil-7.1.3-cp36-abi3-manylinux2010_x86_64.manylinux_2_12_x86_64.manylinux_2_28_x86_64.whl` (`3bb428f9f05c1225a558f53e30ccbad9930b11c3fc206836242de1091d3e7dd3`); line identical: same
- Match: `psutil.process_iter()`
- Justification: psutil/tests/__init__.py:1065 `assert_pid_gone` test helper asserts a pid is absent from `psutil.process_iter()`; psutil test package, not imported by NIJA. (NIJA's own `process_iter` uses in reset_kraken_nonce.py and bot/dashboard_server.py are first-party code reviewed separately.)

```text
        assert pid not in psutil.pids()
        assert pid not in [x.pid for x in psutil.process_iter()]

    def assert_proc_gone(self, proc):
```

### 20. psutil 7.1.3 · `threat-runtime-enumeration`

- File:line: `psutil/tests/__init__.py:1092`
- Scanned dist: `psutil-7.1.3-cp313-cp313t-macosx_10_13_x86_64.whl` (`0005da714eee687b4b8decd3d6cc7c6db36215c9e74e5ad2264b90c3df7d92dc`)
- Installed wheel: `psutil-7.1.3-cp36-abi3-manylinux2010_x86_64.manylinux_2_12_x86_64.manylinux_2_28_x86_64.whl` (`3bb428f9f05c1225a558f53e30ccbad9930b11c3fc206836242de1091d3e7dd3`); line identical: same
- Match: `psutil.process_iter()`
- Justification: psutil/tests/__init__.py:1092 `assert_proc_not_zombie`-style test helper asserts the pid is listed by `process_iter()`; psutil test package, not imported by NIJA. Distinct line from row 19.

```text
            assert proc.pid in psutil.pids()
            assert proc.pid in [x.pid for x in psutil.process_iter()]
            psutil._pmap = {}
            assert proc.pid in [x.pid for x in psutil.process_iter()]
```

### 21. pycryptodome 3.23.0 · `threat-filesystem-read`

- File:line: `Crypto/PublicKey/ECC.py:1214`
- Scanned dist: `pycryptodome-3.23.0-cp27-cp27m-macosx_10_9_x86_64.whl` (`a176b79c49af27d7f6c12e4b178b0824626f40a7b9fed08f712291b6d54bf566`)
- Installed wheel: `pycryptodome-3.23.0-cp37-abi3-manylinux_2_17_x86_64.manylinux2014_x86_64.whl` (`c8987bd3307a39bc03df5c8e0e3d8be0c4c3518b7f044b0f4c15d1aa78f52575`); line identical: same
- Match: `.ssh/id_ecdsa`
- Justification: Docstring describing OpenSSH public-key file format.

```text
        * OpenSSH line, defined in RFC5656_ and RFC8709_ (ASCII).
          This is normally the content of files like ``~/.ssh/id_ecdsa.pub``.

        Supported formats for an ECC **private** key:
```

### 22. python-dotenv 1.2.2 · `threat-filesystem-read`

- File:line: `dotenv/cli.py:34`
- Scanned dist: `python_dotenv-1.2.2-py3-none-any.whl` (`1d8214789a24de455a8b8bd8ae6fe3c6b69a5e3d64aa8a8e5d68e694bbcb285a`)
- Installed wheel: `python_dotenv-1.2.2-py3-none-any.whl` (`1d8214789a24de455a8b8bd8ae6fe3c6b69a5e3d64aa8a8e5d68e694bbcb285a`); line identical: same
- Match: `".env"`
- Justification: dotenv/cli.py:34 `enumerate_env()` builds `os.path.join(cwd, ".env")` for the `dotenv` command-line tool; NIJA does not run the dotenv CLI.

```text
        return None
    path = os.path.join(cwd, ".env")
    return path
```

### 23. python-dotenv 1.2.2 · `threat-filesystem-read`

- File:line: `dotenv/ipython.py:30`
- Scanned dist: `python_dotenv-1.2.2-py3-none-any.whl` (`1d8214789a24de455a8b8bd8ae6fe3c6b69a5e3d64aa8a8e5d68e694bbcb285a`)
- Installed wheel: `python_dotenv-1.2.2-py3-none-any.whl` (`1d8214789a24de455a8b8bd8ae6fe3c6b69a5e3d64aa8a8e5d68e694bbcb285a`); line identical: same
- Match: `".env"`
- Justification: dotenv/ipython.py:30 is the argparse default `default=".env"` for the IPython `%dotenv` magic; only loaded inside IPython, never in NIJA runtime.

```text
        type=str,
        default=".env",
        help="Search in increasingly higher folders for the `dotenv_path`",
    )
```

### 24. python-dotenv 1.2.2 · `threat-filesystem-read`

- File:line: `dotenv/main.py:71`
- Scanned dist: `python_dotenv-1.2.2-py3-none-any.whl` (`1d8214789a24de455a8b8bd8ae6fe3c6b69a5e3d64aa8a8e5d68e694bbcb285a`)
- Installed wheel: `python_dotenv-1.2.2-py3-none-any.whl` (`1d8214789a24de455a8b8bd8ae6fe3c6b69a5e3d64aa8a8e5d68e694bbcb285a`); line identical: same
- Match: `".env"`
- Justification: dotenv/main.py:71 is the literal in a verbose log message ('could not find configuration file %s', `self.dotenv_path or ".env"`); no file access on this line. NIJA calls `load_dotenv()` only in local/ops scripts (e.g. reset_kraken_nonce.py, scripts/reset_state_machine.py).

```text
                    "python-dotenv could not find configuration file %s.",
                    self.dotenv_path or ".env",
                )
            yield io.StringIO("")
```

### 25. pyyaml 6.0.3 · `threat-runtime-dynamic-loader`

- File:line: `yaml/constructor.py:531`
- Scanned dist: `pyyaml-6.0.3-cp310-cp310-macosx_10_13_x86_64.whl` (`214ed4befebe12df36bcc8bc2b64b396ca31be9304b8f59e25c11cf94a4c033b`)
- Installed wheel: `pyyaml-6.0.3-cp311-cp311-manylinux2014_x86_64.manylinux_2_17_x86_64.manylinux_2_28_x86_64.whl` (`b8bb0864c5a28024fac8a632c443c87c5aa6f215c0b126c449ae1a150412f31d`); line identical: same
- Match: `__import__(`
- Justification: yaml/constructor.py:531 `__import__(name)` in `construct_python_module`, guarded by `if unsafe:`; reached only with `yaml.UnsafeLoader`/`unsafe_load`. NIJA has 0 non-test uses of `yaml.load(`, `unsafe_load`, `UnsafeLoader`, `yaml.Loader` or `FullLoader`; its YAML use is `yaml.safe_load`.

```text
            try:
                __import__(name)
            except ImportError as exc:
                raise ConstructorError("while constructing a Python module", mark,
```

### 26. pyyaml 6.0.3 · `threat-runtime-dynamic-loader`

- File:line: `yaml/constructor.py:551`
- Scanned dist: `pyyaml-6.0.3-cp310-cp310-macosx_10_13_x86_64.whl` (`214ed4befebe12df36bcc8bc2b64b396ca31be9304b8f59e25c11cf94a4c033b`)
- Installed wheel: `pyyaml-6.0.3-cp311-cp311-manylinux2014_x86_64.manylinux_2_17_x86_64.manylinux_2_28_x86_64.whl` (`b8bb0864c5a28024fac8a632c443c87c5aa6f215c0b126c449ae1a150412f31d`); line identical: same
- Match: `__import__(`
- Justification: yaml/constructor.py:551 `__import__(module_name)` in `find_python_name`, same `if unsafe:` guard as row 25 but the python/name and python/object path; unreachable from `safe_load`.

```text
            try:
                __import__(module_name)
            except ImportError as exc:
                raise ConstructorError("while constructing a Python object", mark,
```

### 27. pyyaml 6.0.3 · `threat-runtime-dynamic-loader`

- File:line: `yaml/constructor.py:563`
- Scanned dist: `pyyaml-6.0.3-cp310-cp310-macosx_10_13_x86_64.whl` (`214ed4befebe12df36bcc8bc2b64b396ca31be9304b8f59e25c11cf94a4c033b`)
- Installed wheel: `pyyaml-6.0.3-cp311-cp311-manylinux2014_x86_64.manylinux_2_17_x86_64.manylinux_2_28_x86_64.whl` (`b8bb0864c5a28024fac8a632c443c87c5aa6f215c0b126c449ae1a150412f31d`); line identical: same
- Match: `getattr(module,`
- Justification: yaml/constructor.py:563 `getattr(module, object_name)` returns the attribute resolved after the guarded import in rows 25/26; only reached on the unsafe-loader path NIJA does not use.

```text
                    % (object_name, module.__name__), mark)
        return getattr(module, object_name)

    def construct_python_name(self, suffix, node):
```

### 28. setuptools 84.1.0 · `bundled_binary`

- File:line: `(bundled binaries)`
- Scanned dist: `setuptools-84.1.0-py3-none-any.whl` (`5231689c6ac8156cd155cfb98c3fd6fb252c3e7e9bd3d78b64d3c55f132624c9`)
- Installed wheel: `setuptools-84.1.0-py3-none-any.whl` (`5231689c6ac8156cd155cfb98c3fd6fb252c3e7e9bd3d78b64d3c55f132624c9`); line identical: n/a
- Match: `Binary file/s detected in package: e694f4743405c8b5926ff457db6fe7f1a12dec7c16a9c3864784d3f4e07ae097: gui-arm64.exe (exe)`
- Justification: Windows script launchers shipped by setuptools; digests recorded; not used on Linux.

```text
Binary file/s detected in package:
<hex 64 chars elided>: gui-arm64.exe (exe)
<hex 64 chars elided>: gui-64.exe (exe)
<hex 64 chars elided>: gui.exe (exe), gui-32.exe (exe)
```

### 29. setuptools 84.1.0 · `threat-process-download-exec`

- File:line: `setuptools/command/develop.py:37`
- Scanned dist: `setuptools-84.1.0-py3-none-any.whl` (`5231689c6ac8156cd155cfb98c3fd6fb252c3e7e9bd3d78b64d3c55f132624c9`)
- Installed wheel: `setuptools-84.1.0-py3-none-any.whl` (`5231689c6ac8156cd155cfb98c3fd6fb252c3e7e9bd3d78b64d3c55f132624c9`); line identical: same
- Match: `sys.executable, '-m', 'pip', 'install`
- Justification: develop command invoking pip install -e; build-time only.

```text
            list[str],
            [sys.executable, '-m', 'pip', 'install', '-e', '.', '--use-pep517']
            + ['--target', self.install_dir] * bool(self.install_dir)
            + ['--no-deps'] * self.no_deps
```

### 30. sqlalchemy 2.0.58 · `threat-filesystem-autostart`

- File:line: `sqlalchemy/testing/profiling.py:200`
- Scanned dist: `sqlalchemy-2.0.58-cp310-cp310-macosx_11_0_arm64.whl` (`d701a78738b23697270e892924a9a6b56575945ed92f98a46acc3df182ed3e67`)
- Installed wheel: `sqlalchemy-2.0.58-cp311-cp311-manylinux2014_x86_64.manylinux_2_17_x86_64.manylinux_2_28_x86_64.whl` (`3be707b48a7aa68f987ed82b219dff32de67677402a0c05356a631ec0ed86e4d`); line identical: same
- Match: `open(`
- Justification: sqlalchemy/testing/profiling.py:200 `open(self.fname)` reads SQLAlchemy's own profiling stats file in its test harness (scanned macOS cp310 dist; line identical in the installed Linux cp311 wheel). Not a shell profile/autostart file; NIJA has 0 imports of `sqlalchemy.testing`.

```text
        try:
            profile_f = open(self.fname)
        except OSError:
            return
```

### 31. sqlalchemy 2.0.58 · `threat-filesystem-autostart`

- File:line: `sqlalchemy/testing/profiling.py:200`
- Scanned dist: `sqlalchemy-2.0.58-cp311-cp311-manylinux2014_x86_64.manylinux_2_17_x86_64.manylinux_2_28_x86_64.whl` (`3be707b48a7aa68f987ed82b219dff32de67677402a0c05356a631ec0ed86e4d`)
- Installed wheel: `sqlalchemy-2.0.58-cp311-cp311-manylinux2014_x86_64.manylinux_2_17_x86_64.manylinux_2_28_x86_64.whl` (`3be707b48a7aa68f987ed82b219dff32de67677402a0c05356a631ec0ed86e4d`); line identical: same
- Match: `open(`
- Justification: Same line as row 30 (`_read` of the profiling stats file) reported again from the installed Linux cp311 wheel itself; test-harness only, 0 NIJA imports of `sqlalchemy.testing`.

```text
        try:
            profile_f = open(self.fname)
        except OSError:
            return
```

### 32. sqlalchemy 2.0.58 · `threat-filesystem-autostart`

- File:line: `sqlalchemy/testing/profiling.py:219`
- Scanned dist: `sqlalchemy-2.0.58-cp310-cp310-macosx_11_0_arm64.whl` (`d701a78738b23697270e892924a9a6b56575945ed92f98a46acc3df182ed3e67`)
- Installed wheel: `sqlalchemy-2.0.58-cp311-cp311-manylinux2014_x86_64.manylinux_2_17_x86_64.manylinux_2_28_x86_64.whl` (`3be707b48a7aa68f987ed82b219dff32de67677402a0c05356a631ec0ed86e4d`); line identical: same
- Match: `open(`
- Justification: sqlalchemy/testing/profiling.py:219 `open(self.fname, "w")` in `_write` rewrites the profiling stats file named by the test config (scanned macOS cp310 dist); not ~/.profile or any autostart path. Test harness only.

```text
        print("Writing profile file %s" % self.fname)
        profile_f = open(self.fname, "w")
        profile_f.write(self._header())
        for test_key in sorted(self.data):
```

### 33. sqlalchemy 2.0.58 · `threat-filesystem-autostart`

- File:line: `sqlalchemy/testing/profiling.py:219`
- Scanned dist: `sqlalchemy-2.0.58-cp311-cp311-manylinux2014_x86_64.manylinux_2_17_x86_64.manylinux_2_28_x86_64.whl` (`3be707b48a7aa68f987ed82b219dff32de67677402a0c05356a631ec0ed86e4d`)
- Installed wheel: `sqlalchemy-2.0.58-cp311-cp311-manylinux2014_x86_64.manylinux_2_17_x86_64.manylinux_2_28_x86_64.whl` (`3be707b48a7aa68f987ed82b219dff32de67677402a0c05356a631ec0ed86e4d`); line identical: same
- Match: `open(`
- Justification: Same `_write` line as row 32, reported from the installed Linux cp311 wheel; test harness only.

```text
        print("Writing profile file %s" % self.fname)
        profile_f = open(self.fname, "w")
        profile_f.write(self._header())
        for test_key in sorted(self.data):
```

### 34. sqlalchemy 2.0.58 · `threat-filesystem-autostart`

- File:line: `sqlalchemy/testing/profiling.py:303`
- Scanned dist: `sqlalchemy-2.0.58-cp310-cp310-macosx_11_0_arm64.whl` (`d701a78738b23697270e892924a9a6b56575945ed92f98a46acc3df182ed3e67`)
- Installed wheel: `sqlalchemy-2.0.58-cp311-cp311-manylinux2014_x86_64.manylinux_2_17_x86_64.manylinux_2_28_x86_64.whl` (`3be707b48a7aa68f987ed82b219dff32de67677402a0c05356a631ec0ed86e4d`); line identical: same
- Match: `".profile"`
- Justification: sqlalchemy/testing/profiling.py:303 builds a cProfile dump filename with default extension ".profile" (`stats.dump_stats(dumpfile)`) only when `--write-profiles` dumping is enabled; matched the '.profile' string (scanned macOS cp310 dist).

```text
        test_name = _current_test.split(".")[-1]
        dumpfile = "%s_%s%s" % (base, test_name, ext or ".profile")
        stats.dump_stats(dumpfile)
        print("Dumped stats to file %s" % dumpfile)
```

### 35. sqlalchemy 2.0.58 · `threat-filesystem-autostart`

- File:line: `sqlalchemy/testing/profiling.py:303`
- Scanned dist: `sqlalchemy-2.0.58-cp311-cp311-manylinux2014_x86_64.manylinux_2_17_x86_64.manylinux_2_28_x86_64.whl` (`3be707b48a7aa68f987ed82b219dff32de67677402a0c05356a631ec0ed86e4d`)
- Installed wheel: `sqlalchemy-2.0.58-cp311-cp311-manylinux2014_x86_64.manylinux_2_17_x86_64.manylinux_2_28_x86_64.whl` (`3be707b48a7aa68f987ed82b219dff32de67677402a0c05356a631ec0ed86e4d`); line identical: same
- Match: `".profile"`
- Justification: Same `.profile` dump-filename line as row 34, reported from the installed Linux cp311 wheel; test harness only.

```text
        test_name = _current_test.split(".")[-1]
        dumpfile = "%s_%s%s" % (base, test_name, ext or ".profile")
        stats.dump_stats(dumpfile)
        print("Dumped stats to file %s" % dumpfile)
```

### 36. werkzeug 3.1.9 · `threat-runtime-obfuscation-steganography`

- File:line: `werkzeug/debug/tbtools.py:391`
- Scanned dist: `werkzeug-3.1.9-py3-none-any.whl` (`6392e50c78460ba618e5b21f08a71f59c99ce99cdc6cf6e3dd7e6ccca8754fab`)
- Installed wheel: `werkzeug-3.1.9-py3-none-any.whl` (`6392e50c78460ba618e5b21f08a71f59c99ce99cdc6cf6e3dd7e6ccca8754fab`); line identical: same
- Match: ` eval(`
- Justification: Interactive debugger console eval; debugger is not enabled in production.

```text
    def eval(self, code: str) -> t.Any:
        return self.console.eval(code)
```

### 37. alembic 1.13.1 · `capability-filesystem-delete`

- File:line: `alembic/testing/env.py:86`
- Scanned dist: `alembic-1.13.1-py3-none-any.whl` (`2edcc97bed0bd3272611ce3a98d98279e9c209e7186e43e75bbb1b2bdfdbcc43`)
- Installed wheel: `alembic-1.13.1-py3-none-any.whl` (`2edcc97bed0bd3272611ce3a98d98279e9c209e7186e43e75bbb1b2bdfdbcc43`); line identical: same
- Match: `os.unlink(`
- Justification: testing/env.py unlinks the temporary migration env/script files Alembic's own test fixtures create.

```text
    if pyc_path:
        os.unlink(pyc_path)

    with open(path, "w") as f:
```

### 38. alembic 1.13.1 · `capability-filesystem-read`

- File:line: `alembic/testing/fixtures.py:35`
- Scanned dist: `alembic-1.13.1-py3-none-any.whl` (`2edcc97bed0bd3272611ce3a98d98279e9c209e7186e43e75bbb1b2bdfdbcc43`)
- Installed wheel: `alembic-1.13.1-py3-none-any.whl` (`2edcc97bed0bd3272611ce3a98d98279e9c209e7186e43e75bbb1b2bdfdbcc43`); line identical: same
- Match: `.read(`
- Justification: testing/fixtures.py reads a fixture buffer back in Alembic's test helpers.

```text
testing_config = configparser.ConfigParser()
testing_config.read(["test.cfg"])
```

### 39. alembic 1.13.1 · `capability-process-spawn`

- File:line: `alembic/operations/base.py:192`
- Scanned dist: `alembic-1.13.1-py3-none-any.whl` (`2edcc97bed0bd3272611ce3a98d98279e9c209e7186e43e75bbb1b2bdfdbcc43`)
- Installed wheel: `alembic-1.13.1-py3-none-any.whl` (`2edcc97bed0bd3272611ce3a98d98279e9c209e7186e43e75bbb1b2bdfdbcc43`); line identical: same
- Match: `exec(f`
- Justification: operations/base.py exec()s generated source to build Operations proxy methods at import (codegen of its own API), no external input.

```text
            exec(func_text, globals_, lcl)
            setattr(cls, name, lcl[name])
            fn.__func__.__doc__ = (
```

### 40. anyio 4.14.2 · `capability-filesystem-read`

- File:line: `anyio/_backends/_asyncio.py:1078`
- Scanned dist: `anyio-4.14.2-py3-none-any.whl` (`9f505dda5ac9f0c8309b5e8bd445a8c2bf7246f3ce950121e45ea15bc41d1494`)
- Installed wheel: `anyio-4.14.2-py3-none-any.whl` (`9f505dda5ac9f0c8309b5e8bd445a8c2bf7246f3ce950121e45ea15bc41d1494`); line identical: same
- Match: `.read(`
- Justification: _backends/_asyncio.py reads from a stream/socket wrapper; core async I/O.

```text
        data = await self._stream.read(max_bytes)
        if data:
            return data
```

### 41. anyio 4.14.2 · `capability-filesystem-write-executable`

- File:line: `anyio/_core/_fileio.py:721`
- Scanned dist: `anyio-4.14.2-py3-none-any.whl` (`9f505dda5ac9f0c8309b5e8bd445a8c2bf7246f3ce950121e45ea15bc41d1494`)
- Installed wheel: `anyio-4.14.2-py3-none-any.whl` (`9f505dda5ac9f0c8309b5e8bd445a8c2bf7246f3ce950121e45ea15bc41d1494`); line identical: same
- Match: `0o777`
- Justification: _core/_fileio.py default mode 0o777 for Path.mkdir/touch wrappers mirrors pathlib (umask applies).

```text
    async def mkdir(
        self, mode: int = 0o777, parents: bool = False, exist_ok: bool = False
    ) -> None:
        await to_thread.run_sync(
```

### 42. anyio 4.14.2 · `capability-network-outbound`

- File:line: `anyio/_backends/_trio.py:1349`
- Scanned dist: `anyio-4.14.2-py3-none-any.whl` (`9f505dda5ac9f0c8309b5e8bd445a8c2bf7246f3ce950121e45ea15bc41d1494`)
- Installed wheel: `anyio-4.14.2-py3-none-any.whl` (`9f505dda5ac9f0c8309b5e8bd445a8c2bf7246f3ce950121e45ea15bc41d1494`); line identical: same
- Match: `socket.getaddrinfo(`
- Justification: _backends/_trio.py getaddrinfo() for its async DNS resolution API.

```text
    ]:
        return await trio.socket.getaddrinfo(host, port, family, type, proto, flags)

    @classmethod
```

### 43. anyio 4.14.2 · `capability-process-schedule`

- File:line: `anyio/_backends/_asyncio.py:413`
- Scanned dist: `anyio-4.14.2-py3-none-any.whl` (`9f505dda5ac9f0c8309b5e8bd445a8c2bf7246f3ce950121e45ea15bc41d1494`)
- Installed wheel: `anyio-4.14.2-py3-none-any.whl` (`9f505dda5ac9f0c8309b5e8bd445a8c2bf7246f3ce950121e45ea15bc41d1494`); line identical: same
- Match: `.Timer`
- Justification: _backends/_asyncio.py threading.Timer-style scheduling used for cancellation/timeouts.

```text
        self._active = False
        self._timeout_handle: asyncio.TimerHandle | None = None
        self._cancel_handle: asyncio.Handle | None = None
        self._tasks: set[asyncio.Task] = set()
```

### 44. anyio 4.14.2 · `capability-process-spawn`

- File:line: `anyio/to_interpreter.py:123`
- Scanned dist: `anyio-4.14.2-py3-none-any.whl` (`9f505dda5ac9f0c8309b5e8bd445a8c2bf7246f3ce950121e45ea15bc41d1494`)
- Installed wheel: `anyio-4.14.2-py3-none-any.whl` (`9f505dda5ac9f0c8309b5e8bd445a8c2bf7246f3ce950121e45ea15bc41d1494`); line identical: same
- Match: `exec(s`
- Justification: to_interpreter.py exec()s a fixed bootstrap string inside a subinterpreter worker it created.

```text
            _interpqueues.put(self._queue_id, item, *QUEUE_PICKLE_ARGS)
            exc_info = _interpreters.exec(self._interpreter_id, _run_func)
            if exc_info:
                raise BrokenWorkerInterpreter(exc_info)
```

### 45. argon2-cffi-bindings 25.1.0 · `capability-process-spawn`

- File:line: `_argon2_cffi_bindings/_ffi_build.py:14`
- Scanned dist: `argon2_cffi_bindings-25.1.0-cp314-cp314t-macosx_10_13_universal2.whl` (`3d3f05610594151994ca9ccb3c771115bdb4daef161976a266f0dd8aa9996b8f`)
- Installed wheel: `argon2_cffi_bindings-25.1.0-cp39-abi3-manylinux_2_26_x86_64.manylinux_2_28_x86_64.whl` (`d3e924cfc503018a714f94a49a149fdc0b644eaead5d1f089330399134fa028a`); line identical: same
- Match: `system(`
- Justification: _ffi_build.py calls system() at build time to probe the compiler; not imported at runtime.

```text
use_sse2 = os.environ.get("ARGON2_CFFI_USE_SSE2", None)
windows = platform.system() == "Windows"
# Free-threaded CPython doesn't support limited API.
limited_api = not sysconfig.get_config_var("Py_GIL_DISABLED")
```

### 46. beautifulsoup4 4.14.2 · `capability-filesystem-read`

- File:line: `bs4/__init__.py:443`
- Scanned dist: `beautifulsoup4-4.14.2-py3-none-any.whl` (`5ef6fa3a8cbece8488d66985560f97ed091e22bbc4e9c2338508a9d5de6d4515`)
- Installed wheel: `beautifulsoup4-4.14.2-py3-none-any.whl` (`5ef6fa3a8cbece8488d66985560f97ed091e22bbc4e9c2338508a9d5de6d4515`); line identical: same
- Match: `.read(`
- Justification: __init__.py reads markup from a file-like object passed by the caller.

```text
        if hasattr(markup, "read"):  # It's a file-type object.
            markup = cast(io.IOBase, markup).read()
        elif not isinstance(markup, (bytes, str)) and not hasattr(markup, "__len__"):
            raise TypeError(
```

### 47. beautifulsoup4 4.14.2 · `capability-network-outbound`

- File:line: `bs4/dammit.py:1010`
- Scanned dist: `beautifulsoup4-4.14.2-py3-none-any.whl` (`5ef6fa3a8cbece8488d66985560f97ed091e22bbc4e9c2338508a9d5de6d4515`)
- Installed wheel: `beautifulsoup4-4.14.2-py3-none-any.whl` (`5ef6fa3a8cbece8488d66985560f97ed091e22bbc4e9c2338508a9d5de6d4515`); line identical: same
- Match: `.lookup(`
- Justification: dammit.py codecs.lookup() of an encoding name, flagged by the lookup() name match; no network.

```text
        try:
            codecs.lookup(charset)
            codec = charset
        except (LookupError, ValueError):
```

### 48. boto3 1.34.162 · `capability-filesystem-delete`

- File:line: `boto3/compat.py:33`
- Scanned dist: `boto3-1.34.162-py3-none-any.whl` (`d6f6096bdab35a0c0deff469563b87d184a28df7689790f7fe7be98502b7c590`)
- Installed wheel: `boto3-1.34.162-py3-none-any.whl` (`d6f6096bdab35a0c0deff469563b87d184a28df7689790f7fe7be98502b7c590`); line identical: same
- Match: `os.remove(`
- Justification: compat.py os.remove() inside the rename_file helper used by S3 transfers.

```text
        try:
            os.remove(new_filename)
        except OSError as e:
            if not e.errno == errno.ENOENT:
```

### 49. boto3 1.34.162 · `capability-filesystem-read`

- File:line: `boto3/docs/service.py:202`
- Scanned dist: `boto3-1.34.162-py3-none-any.whl` (`d6f6096bdab35a0c0deff469563b87d184a28df7689790f7fe7be98502b7c590`)
- Installed wheel: `boto3-1.34.162-py3-none-any.whl` (`d6f6096bdab35a0c0deff469563b87d184a28df7689790f7fe7be98502b7c590`); line identical: same
- Match: `.read(`
- Justification: docs/service.py reads service model JSON for doc generation.

```text
            with open(examples_file) as f:
                section.write(f.read())
```

### 50. botocore 1.34.162 · `capability-filesystem-delete`

- File:line: `botocore/utils.py:3511`
- Scanned dist: `botocore-1.34.162-py3-none-any.whl` (`2d918b02db88d27a75b48275e6fb2506e9adaaddbec1ffa6a8a0898b34e769be`)
- Installed wheel: `botocore-1.34.162-py3-none-any.whl` (`2d918b02db88d27a75b48275e6fb2506e9adaaddbec1ffa6a8a0898b34e769be`); line identical: same
- Match: `.unlink(`
- Justification: utils.py unlink() of a temporary/cached credential file it wrote.

```text
            key_path = Path(actual_key)
            key_path.unlink()
        except FileNotFoundError:
            raise KeyError(cache_key)
```

### 51. botocore 1.34.162 · `capability-filesystem-read`

- File:line: `botocore/awsrequest.py:161`
- Scanned dist: `botocore-1.34.162-py3-none-any.whl` (`2d918b02db88d27a75b48275e6fb2506e9adaaddbec1ffa6a8a0898b34e769be`)
- Installed wheel: `botocore-1.34.162-py3-none-any.whl` (`2d918b02db88d27a75b48275e6fb2506e9adaaddbec1ffa6a8a0898b34e769be`); line identical: same
- Match: `.readline(`
- Justification: awsrequest.py readline() of the HTTP response for 100-continue handling.

```text
        while current != b'\r\n':
            current = fp.readline()

    def _handle_expect_response(self, message_body):
```

### 52. botocore 1.34.162 · `capability-network-download`

- File:line: `botocore/handlers.py:343`
- Scanned dist: `botocore-1.34.162-py3-none-any.whl` (`2d918b02db88d27a75b48275e6fb2506e9adaaddbec1ffa6a8a0898b34e769be`)
- Installed wheel: `botocore-1.34.162-py3-none-any.whl` (`2d918b02db88d27a75b48275e6fb2506e9adaaddbec1ffa6a8a0898b34e769be`); line identical: same
- Match: `http.get(`
- Justification: handlers.py http.get on the IMDS/endpoint path as part of the AWS SDK.

```text
def add_expect_header(model, params, **kwargs):
    if model.http.get('method', '') not in ['PUT', 'POST']:
        return
    if 'body' in params:
```

### 53. botocore 1.34.162 · `capability-network-outbound`

- File:line: `botocore/args.py:418`
- Scanned dist: `botocore-1.34.162-py3-none-any.whl` (`2d918b02db88d27a75b48275e6fb2506e9adaaddbec1ffa6a8a0898b34e769be`)
- Installed wheel: `botocore-1.34.162-py3-none-any.whl` (`2d918b02db88d27a75b48275e6fb2506e9adaaddbec1ffa6a8a0898b34e769be`); line identical: same
- Match: `resolve(`
- Justification: args.py endpoint resolve() name match; endpoint resolution, not raw network.

```text
        ):
            endpoint = endpoint_bridge.resolve('s3')
            endpoint_config['signing_region'] = endpoint['signing_region']
            endpoint_config['region_name'] = endpoint['region_name']
```

### 54. botocore 1.34.162 · `capability-process-spawn`

- File:line: `botocore/credentials.py:989`
- Scanned dist: `botocore-1.34.162-py3-none-any.whl` (`2d918b02db88d27a75b48275e6fb2506e9adaaddbec1ffa6a8a0898b34e769be`)
- Installed wheel: `botocore-1.34.162-py3-none-any.whl` (`2d918b02db88d27a75b48275e6fb2506e9adaaddbec1ffa6a8a0898b34e769be`); line identical: same
- Match: `subprocess.Popen`
- Justification: credentials.py Popen of the user-configured credential_process (documented AWS feature); NIJA does not set credential_process.

```text
    def __init__(self, profile_name, load_config, popen=subprocess.Popen):
        self._profile_name = profile_name
        self._load_config = load_config
```

### 55. cffi 2.0.0 · `capability-filesystem-delete`

- File:line: `cffi/recompiler.py:1453`
- Scanned dist: `cffi-2.0.0-cp310-cp310-macosx_10_13_x86_64.whl` (`0cf2d91ecc3fcc0625c2c530fe004f82c110405f101548512cce44322fa8ac44`)
- Installed wheel: `cffi-2.0.0-cp311-cp311-manylinux2014_x86_64.manylinux_2_17_x86_64.whl` (`8941aaadaf67246224cee8c3803777eed332a19d909b47e29c9842ef1e79ac26`); line identical: same
- Match: `os.unlink(`
- Justification: recompiler.py unlinks a temporary generated C file during ffi compilation.

```text
        except OSError:
            os.unlink(target_file)
            os.rename(tmp_file, target_file)
        return True
```

### 56. cffi 2.0.0 · `capability-filesystem-read`

- File:line: `cffi/recompiler.py:291`
- Scanned dist: `cffi-2.0.0-cp310-cp310-macosx_10_13_x86_64.whl` (`0cf2d91ecc3fcc0625c2c530fe004f82c110405f101548512cce44322fa8ac44`)
- Installed wheel: `cffi-2.0.0-cp311-cp311-manylinux2014_x86_64.manylinux_2_17_x86_64.whl` (`8941aaadaf67246224cee8c3803777eed332a19d909b47e29c9842ef1e79ac26`); line identical: same
- Match: `.readlines(`
- Justification: recompiler.py readlines() of an existing generated source to compare before rewrite.

```text
        g = open(os.path.join(os.path.dirname(__file__), filename), 'r')
        lines = g.readlines()
        g.close()
        return lines
```

### 57. cffi 2.0.0 · `capability-filesystem-write-executable`

- File:line: `cffi/verifier.py:184`
- Scanned dist: `cffi-2.0.0-cp310-cp310-macosx_10_13_x86_64.whl` (`0cf2d91ecc3fcc0625c2c530fe004f82c110405f101548512cce44322fa8ac44`)
- Installed wheel: `cffi-2.0.0-cp311-cp311-manylinux2014_x86_64.manylinux_2_17_x86_64.whl` (`8941aaadaf67246224cee8c3803777eed332a19d909b47e29c9842ef1e79ac26`); line identical: same
- Match: `open(self.so`
- Justification: verifier.py opens the compiled .so it builds (legacy verify path).

```text
            if os.path.exists(self.sourcefilename):
                with open(self.sourcefilename, "r") as fp:
                    needs_written = not (fp.read() == source_data)
            else:
```

### 58. cffi 2.0.0 · `capability-process-spawn`

- File:line: `cffi/pkgconfig.py:33`
- Scanned dist: `cffi-2.0.0-cp310-cp310-macosx_10_13_x86_64.whl` (`0cf2d91ecc3fcc0625c2c530fe004f82c110405f101548512cce44322fa8ac44`)
- Installed wheel: `cffi-2.0.0-cp311-cp311-manylinux2014_x86_64.manylinux_2_17_x86_64.whl` (`8941aaadaf67246224cee8c3803777eed332a19d909b47e29c9842ef1e79ac26`); line identical: same
- Match: `subprocess.Popen`
- Justification: pkgconfig.py Popen('pkg-config') at build time to find library flags.

```text
    try:
        pc = subprocess.Popen(a, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except EnvironmentError as e:
        raise PkgConfigError("cannot run pkg-config: %s" % (str(e).strip(),))
```

### 59. charset-normalizer 3.4.4 · `capability-filesystem-read`

- File:line: `charset_normalizer/api.py:562`
- Scanned dist: `charset_normalizer-3.4.4-cp310-cp310-macosx_10_9_universal2.whl` (`e824f1492727fa856dd6eda4f7cee25f8518a12f3c4a56a74e8095695089cf6d`)
- Installed wheel: `charset_normalizer-3.4.4-cp311-cp311-manylinux2014_x86_64.manylinux_2_17_x86_64.manylinux_2_28_x86_64.whl` (`840c25fb618a231545cbab0564a799f101b63b9901f2569faecd6b222ac72381`); line identical: same
- Match: `.read(`
- Justification: api.py from_path() reads the file whose encoding the caller asked to detect.

```text
    return from_bytes(
        fp.read(),
        steps,
        chunk_size,
```

### 60. click 8.3.1 · `capability-filesystem-delete`

- File:line: `click/_termui_impl.py:408`
- Scanned dist: `click-8.3.1-py3-none-any.whl` (`981153a64e25f12d547d3426c367a4857371575ee7ad18df2a6183ab0545b2a6`)
- Installed wheel: `click-8.3.1-py3-none-any.whl` (`981153a64e25f12d547d3426c367a4857371575ee7ad18df2a6183ab0545b2a6`); line identical: same
- Match: `os.unlink(`
- Justification: _termui_impl.py unlinks the temporary file used by click.edit().

```text
    finally:
        os.unlink(filename)
```

### 61. click 8.3.1 · `capability-filesystem-read`

- File:line: `click/_compat.py:111`
- Scanned dist: `click-8.3.1-py3-none-any.whl` (`981153a64e25f12d547d3426c367a4857371575ee7ad18df2a6183ab0545b2a6`)
- Installed wheel: `click-8.3.1-py3-none-any.whl` (`981153a64e25f12d547d3426c367a4857371575ee7ad18df2a6183ab0545b2a6`); line identical: same
- Match: `.read(`
- Justification: _compat.py reads from a binary stream wrapper.

```text
        return self._stream.read(size)

    def readable(self) -> bool:
```

### 62. click 8.3.1 · `capability-filesystem-write-executable`

- File:line: `click/_compat.py:445`
- Scanned dist: `click-8.3.1-py3-none-any.whl` (`981153a64e25f12d547d3426c367a4857371575ee7ad18df2a6183ab0545b2a6`)
- Installed wheel: `click-8.3.1-py3-none-any.whl` (`981153a64e25f12d547d3426c367a4857371575ee7ad18df2a6183ab0545b2a6`); line identical: same
- Match: `os.chmod(`
- Justification: _compat.py os.chmod() in atomic-file helper preserving the target's mode.

```text
    if perm is not None:
        os.chmod(tmp_filename, perm)  # in case perm includes bits in umask

    f = _wrap_io_open(fd, mode, encoding, errors)
```

### 63. click 8.3.1 · `capability-network-outbound`

- File:line: `click/_compat.py:43`
- Scanned dist: `click-8.3.1-py3-none-any.whl` (`981153a64e25f12d547d3426c367a4857371575ee7ad18df2a6183ab0545b2a6`)
- Installed wheel: `click-8.3.1-py3-none-any.whl` (`981153a64e25f12d547d3426c367a4857371575ee7ad18df2a6183ab0545b2a6`); line identical: same
- Match: `.lookup(`
- Justification: _compat.py codecs.lookup() of the stream encoding; no network.

```text
    try:
        return codecs.lookup(encoding).name == "ascii"
    except LookupError:
        return False
```

### 64. click 8.3.1 · `capability-process-spawn`

- File:line: `click/_termui_impl.py:454`
- Scanned dist: `click-8.3.1-py3-none-any.whl` (`981153a64e25f12d547d3426c367a4857371575ee7ad18df2a6183ab0545b2a6`)
- Installed wheel: `click-8.3.1-py3-none-any.whl` (`981153a64e25f12d547d3426c367a4857371575ee7ad18df2a6183ab0545b2a6`); line identical: same
- Match: `subprocess.Popen`
- Justification: _termui_impl.py Popen of the user's $PAGER/$EDITOR for click.echo_via_pager/edit.

```text
    c = subprocess.Popen(
        [str(cmd_path)] + cmd_params,
        shell=False,
```

### 65. coinbase 2.1.0 · `capability-filesystem-read`

- File:line: `coinbase-2.1.0/setup.py:6`
- Scanned dist: `coinbase-2.1.0.tar.gz` (`65ced674f3ecc0b51db1fdad83d7574c35fb82787ebae81479dc7fb6f40fdb54`)
- Installed wheel: `coinbase-2.1.0.tar.gz` (`65ced674f3ecc0b51db1fdad83d7574c35fb82787ebae81479dc7fb6f40fdb54`); line identical: same
- Match: `.read(`
- Justification: setup.py reads README for long_description at build time only.

```text
README = open(os.path.join(os.path.dirname(__file__), 'PYPIREADME.rst')).read()
REQUIREMENTS = [
    line.strip() for line in open(os.path.join(os.path.dirname(__file__),
```

### 66. email-validator 2.3.0 · `capability-network-outbound`

- File:line: `email_validator/deliverability.py:7`
- Scanned dist: `email_validator-2.3.0-py3-none-any.whl` (`80f13f623413e6b197ae73bb10bf4eb0908faf509ad8362c5edeb0be7fd450b4`)
- Installed wheel: `email_validator-2.3.0-py3-none-any.whl` (`80f13f623413e6b197ae73bb10bf4eb0908faf509ad8362c5edeb0be7fd450b4`); line identical: same
- Match: `dns.resolver`
- Justification: deliverability.py imports dns.resolver for optional MX deliverability checks.

```text
import dns.resolver
import dns.exception
```

### 67. fastapi 0.135.0 · `capability-filesystem-read`

- File:line: `fastapi/datastructures.py:102`
- Scanned dist: `fastapi-0.135.0-py3-none-any.whl` (`31e2ddc78d6406c6f7d5d7b9996a057985e2600fbe7e9ba6ace8205d48dff688`)
- Installed wheel: `fastapi-0.135.0-py3-none-any.whl` (`31e2ddc78d6406c6f7d5d7b9996a057985e2600fbe7e9ba6ace8205d48dff688`); line identical: same
- Match: `.read(`
- Justification: datastructures.py UploadFile.read() of the client-uploaded body.

```text
        """
        return await super().read(size)

    async def seek(
```

### 68. flask 3.1.3 · `capability-filesystem-read`

- File:line: `flask/cli.py:1031`
- Scanned dist: `flask-3.1.3-py3-none-any.whl` (`f4bcbefc124291925f1a26446da31a5178f9483862233b23c0c96a20701f670c`)
- Installed wheel: `flask-3.1.3-py3-none-any.whl` (`f4bcbefc124291925f1a26446da31a5178f9483862233b23c0c96a20701f670c`); line identical: same
- Match: `.read(`
- Justification: cli.py reads PYTHONSTARTUP for the interactive `flask shell` command.

```text
        with open(startup) as f:
            eval(compile(f.read(), startup, "exec"), ctx)

    ctx.update(current_app.make_shell_context())
```

### 69. flask 3.1.3 · `capability-process-spawn`

- File:line: `flask/cli.py:1031`
- Scanned dist: `flask-3.1.3-py3-none-any.whl` (`f4bcbefc124291925f1a26446da31a5178f9483862233b23c0c96a20701f670c`)
- Installed wheel: `flask-3.1.3-py3-none-any.whl` (`f4bcbefc124291925f1a26446da31a5178f9483862233b23c0c96a20701f670c`); line identical: same
- Match: `eval(c`
- Justification: cli.py eval(compile(...)) of PYTHONSTARTUP in `flask shell`; CLI-only, not used in production.

```text
        with open(startup) as f:
            eval(compile(f.read(), startup, "exec"), ctx)

    ctx.update(current_app.make_shell_context())
```

### 70. google-api-python-client 2.116.0 · `capability-filesystem-read`

- File:line: `googleapiclient/http.py:820`
- Scanned dist: `google_api_python_client-2.116.0-py2.py3-none-any.whl` (`846e44417c6b7385fa5f5a46cb6b9d23327754c560830245ee53a577c5e44cec`)
- Installed wheel: `google_api_python_client-2.116.0-py2.py3-none-any.whl` (`846e44417c6b7385fa5f5a46cb6b9d23327754c560830245ee53a577c5e44cec`); line identical: same
- Match: `.read(`
- Justification: http.py reads the media upload stream the caller supplied.

```text
            n = end - cur
        return self._stream.read(n)
```

### 71. google-api-python-client 2.116.0 · `capability-network-download`

- File:line: `googleapiclient/http.py:191`
- Scanned dist: `google_api_python_client-2.116.0-py2.py3-none-any.whl` (`846e44417c6b7385fa5f5a46cb6b9d23327754c560830245ee53a577c5e44cec`)
- Installed wheel: `google_api_python_client-2.116.0-py2.py3-none-any.whl` (`846e44417c6b7385fa5f5a46cb6b9d23327754c560830245ee53a577c5e44cec`); line identical: same
- Match: `http.request(`
- Justification: http.py http.request() of Google API endpoints, the library's purpose.

```text
            exception = None
            resp, content = http.request(uri, method, *args, **kwargs)
        # Retry on SSL errors and socket timeout errors.
        except _ssl_SSLError as ssl_error:
```

### 72. google-auth 2.27.0 · `capability-filesystem-read`

- File:line: `google/auth/compute_engine/_metadata.py:95`
- Scanned dist: `google_auth-2.27.0-py2.py3-none-any.whl` (`8e4bad367015430ff253fe49d500fdc3396c1a434db5740828c728e45bcce245`)
- Installed wheel: `google_auth-2.27.0-py2.py3-none-any.whl` (`8e4bad367015430ff253fe49d500fdc3396c1a434db5740828c728e45bcce245`); line identical: same
- Match: `.read(`
- Justification: compute_engine/_metadata.py reads the GCE product-name file to detect GCE.

```text
        with open(_GCE_PRODUCT_NAME_FILE, "r") as file_obj:
            content = file_obj.read().strip()

    except Exception:
```

### 73. google-auth 2.27.0 · `capability-network-download`

- File:line: `google/auth/transport/urllib3.py:140`
- Scanned dist: `google_auth-2.27.0-py2.py3-none-any.whl` (`8e4bad367015430ff253fe49d500fdc3396c1a434db5740828c728e45bcce245`)
- Installed wheel: `google_auth-2.27.0-py2.py3-none-any.whl` (`8e4bad367015430ff253fe49d500fdc3396c1a434db5740828c728e45bcce245`); line identical: same
- Match: `http.request(`
- Justification: transport/urllib3.py http.request() for token/metadata endpoints.

```text
            _LOGGER.debug("Making request: %s %s", method, url)
            response = self.http.request(
                method, url, body=body, headers=headers, **kwargs
            )
```

### 74. google-auth 2.27.0 · `capability-process-spawn`

- File:line: `google/auth/_cloud_sdk.py:88`
- Scanned dist: `google_auth-2.27.0-py2.py3-none-any.whl` (`8e4bad367015430ff253fe49d500fdc3396c1a434db5740828c728e45bcce245`)
- Installed wheel: `google_auth-2.27.0-py2.py3-none-any.whl` (`8e4bad367015430ff253fe49d500fdc3396c1a434db5740828c728e45bcce245`); line identical: same
- Match: `subprocess.check_output`
- Justification: _cloud_sdk.py check_output('gcloud config ...') to read gcloud defaults when present.

```text
    with open(os.devnull, "w") as devnull:
        output = subprocess.check_output(command, stderr=devnull)
    return output
```

### 75. gunicorn 23.0.0 · `capability-filesystem-delete`

- File:line: `gunicorn/arbiter.py:236`
- Scanned dist: `gunicorn-23.0.0-py3-none-any.whl` (`ec400d38950de4dfd418cff8328b2c8faed0edb0d517d3394e457c317908ca4d`)
- Installed wheel: `gunicorn-23.0.0-py3-none-any.whl` (`ec400d38950de4dfd418cff8328b2c8faed0edb0d517d3394e457c317908ca4d`); line identical: same
- Match: `.unlink(`
- Justification: arbiter.py unlinks its pidfile/socket on shutdown.

```text
            if self.pidfile is not None:
                self.pidfile.unlink()
            sys.exit(-1)
```

### 76. gunicorn 23.0.0 · `capability-filesystem-read`

- File:line: `gunicorn/arbiter.py:362`
- Scanned dist: `gunicorn-23.0.0-py3-none-any.whl` (`ec400d38950de4dfd418cff8328b2c8faed0edb0d517d3394e457c317908ca4d`)
- Installed wheel: `gunicorn-23.0.0-py3-none-any.whl` (`ec400d38950de4dfd418cff8328b2c8faed0edb0d517d3394e457c317908ca4d`); line identical: same
- Match: `.read(`
- Justification: arbiter.py reads the worker wake-up pipe.

```text
                return
            while os.read(self.PIPE[0], 1):
                pass
        except OSError as e:
```

### 77. gunicorn 23.0.0 · `capability-filesystem-write-executable`

- File:line: `gunicorn/pidfile.py:44`
- Scanned dist: `gunicorn-23.0.0-py3-none-any.whl` (`ec400d38950de4dfd418cff8328b2c8faed0edb0d517d3394e457c317908ca4d`)
- Installed wheel: `gunicorn-23.0.0-py3-none-any.whl` (`ec400d38950de4dfd418cff8328b2c8faed0edb0d517d3394e457c317908ca4d`); line identical: same
- Match: `os.chmod(`
- Justification: pidfile.py chmod 0o644 (octal 420) on the pidfile; not executable.

```text
        # set permissions to -rw-r--r--
        os.chmod(self.fname, 420)

    def rename(self, path):
```

### 78. gunicorn 23.0.0 · `capability-network-outbound`

- File:line: `gunicorn/sock.py:24`
- Scanned dist: `gunicorn-23.0.0-py3-none-any.whl` (`ec400d38950de4dfd418cff8328b2c8faed0edb0d517d3394e457c317908ca4d`)
- Installed wheel: `gunicorn-23.0.0-py3-none-any.whl` (`ec400d38950de4dfd418cff8328b2c8faed0edb0d517d3394e457c317908ca4d`); line identical: same
- Match: `socket.socket(self.FAMILY, socket.SOCK_STREAM`
- Justification: sock.py creates the listening socket it serves on.

```text
        if fd is None:
            sock = socket.socket(self.FAMILY, socket.SOCK_STREAM)
            bound = False
        else:
```

### 79. gunicorn 23.0.0 · `capability-process-spawn`

- File:line: `gunicorn/workers/geventlet.py:83`
- Scanned dist: `gunicorn-23.0.0-py3-none-any.whl` (`ec400d38950de4dfd418cff8328b2c8faed0edb0d517d3394e457c317908ca4d`)
- Installed wheel: `gunicorn-23.0.0-py3-none-any.whl` (`ec400d38950de4dfd418cff8328b2c8faed0edb0d517d3394e457c317908ca4d`); line identical: same
- Match: `spawn(`
- Justification: workers/geventlet.py eventlet spawn() of request greenlets.

```text
            conn, addr = sock.accept()
            gt = pool.spawn(handle, conn, addr)
            gt.link(_eventlet_stop, server_gt, conn)
            conn, addr, gt = None, None, None
```

### 80. httpcore 1.0.9 · `capability-filesystem-read`

- File:line: `httpcore/_models.py:408`
- Scanned dist: `httpcore-1.0.9-py3-none-any.whl` (`2d400746a40668fc9dec9810239072b40b4484b640a8c38fd654a024c7a1bf55`)
- Installed wheel: `httpcore-1.0.9-py3-none-any.whl` (`2d400746a40668fc9dec9810239072b40b4484b640a8c38fd654a024c7a1bf55`); line identical: same
- Match: `.read(`
- Justification: _models.py reads the response stream.

```text
                    "Attempted to access 'response.content' on a streaming response. "
                    "Call 'response.read()' first."
                )
            else:
```

### 81. httpcore 1.0.9 · `capability-network-outbound`

- File:line: `httpcore/_backends/sync.py:236`
- Scanned dist: `httpcore-1.0.9-py3-none-any.whl` (`2d400746a40668fc9dec9810239072b40b4484b640a8c38fd654a024c7a1bf55`)
- Installed wheel: `httpcore-1.0.9-py3-none-any.whl` (`2d400746a40668fc9dec9810239072b40b4484b640a8c38fd654a024c7a1bf55`); line identical: same
- Match: `socket.socket(socket.AF_UNIX, socket.SOCK_STREAM`
- Justification: _backends/sync.py AF_UNIX socket for unix-domain transport, the library's purpose.

```text
        with map_exceptions(exc_map):
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            for option in socket_options:
                sock.setsockopt(*option)
```

### 82. httpx 0.28.1 · `capability-filesystem-read`

- File:line: `httpx/_auth.py:72`
- Scanned dist: `httpx-0.28.1-py3-none-any.whl` (`d909fcccc110f8c7faf814ca82a9a4d816bc5a6dbfea25d6591d6985b8ba59ad`)
- Installed wheel: `httpx-0.28.1-py3-none-any.whl` (`d909fcccc110f8c7faf814ca82a9a4d816bc5a6dbfea25d6591d6985b8ba59ad`); line identical: same
- Match: `.read(`
- Justification: _auth.py reads request body for digest auth hashing.

```text
        if self.requires_request_body:
            request.read()

        flow = self.auth_flow(request)
```

### 83. httpx 0.28.1 · `capability-network-outbound`

- File:line: `httpx/_models.py:1243`
- Scanned dist: `httpx-0.28.1-py3-none-any.whl` (`d909fcccc110f8c7faf814ca82a9a4d816bc5a6dbfea25d6591d6985b8ba59ad`)
- Installed wheel: `httpx-0.28.1-py3-none-any.whl` (`d909fcccc110f8c7faf814ca82a9a4d816bc5a6dbfea25d6591d6985b8ba59ad`); line identical: same
- Match: `urllib.request.Request`
- Justification: _models.py builds a urllib.request.Request for cookie-jar compatibility.

```text
    class _CookieCompatRequest(urllib.request.Request):
        """
        Wraps a `Request` instance up in a compatibility interface suitable
```

### 84. hvac 2.4.0 · `capability-network-lolbas`

- File:line: `hvac/api/secrets_engines/gcp.py:681`
- Scanned dist: `hvac-2.4.0-py3-none-any.whl` (`008db5efd8c2f77bd37d2368ea5f713edceae1c65f11fd608393179478649e0f`)
- Installed wheel: `hvac-2.4.0-py3-none-any.whl` (`008db5efd8c2f77bd37d2368ea5f713edceae1c65f11fd608393179478649e0f`); line identical: same
- Match: `curl -H`
- Justification: api/secrets_engines/gcp.py docstring example 'curl -H Authorization'; text only.

```text
        This OAuth access token can be used in GCP API calls, e.g. curl -H "Authorization: Bearer $TOKEN" ...

        Supported methods:
```

### 85. itsdangerous 2.2.0 · `capability-filesystem-read`

- File:line: `itsdangerous/serializer.py:349`
- Scanned dist: `itsdangerous-2.2.0-py3-none-any.whl` (`c6242fc49e35958c8b15141343aa660db5fc54d4f13a1db01a3f5891b98700ef`)
- Installed wheel: `itsdangerous-2.2.0-py3-none-any.whl` (`c6242fc49e35958c8b15141343aa660db5fc54d4f13a1db01a3f5891b98700ef`); line identical: same
- Match: `.read(`
- Justification: serializer.py load() reads a caller-supplied file object.

```text
        """Like :meth:`loads` but loads from a file."""
        return self.loads(f.read(), salt)

    def loads_unsafe(
```

### 86. jinja2 3.1.6 · `capability-filesystem-delete`

- File:line: `jinja2/bccache.py:294`
- Scanned dist: `jinja2-3.1.6-py3-none-any.whl` (`85ece4451f492d0c13c5dd7c13a64681a86afae63a5f347908daf103ce6d2f67`)
- Installed wheel: `jinja2-3.1.6-py3-none-any.whl` (`85ece4451f492d0c13c5dd7c13a64681a86afae63a5f347908daf103ce6d2f67`); line identical: same
- Match: `os.remove(`
- Justification: bccache.py removes stale bytecode-cache files it created.

```text
            try:
                os.remove(f.name)
            except OSError:
                # Another process may have called clear(). On Windows,
```

### 87. jinja2 3.1.6 · `capability-filesystem-read`

- File:line: `jinja2/bccache.py:68`
- Scanned dist: `jinja2-3.1.6-py3-none-any.whl` (`85ece4451f492d0c13c5dd7c13a64681a86afae63a5f347908daf103ce6d2f67`)
- Installed wheel: `jinja2-3.1.6-py3-none-any.whl` (`85ece4451f492d0c13c5dd7c13a64681a86afae63a5f347908daf103ce6d2f67`); line identical: same
- Match: `.read(`
- Justification: bccache.py reads a bytecode-cache bucket.

```text
        # make sure the magic header is correct
        magic = f.read(len(bc_magic))
        if magic != bc_magic:
            self.reset()
```

### 88. jinja2 3.1.6 · `capability-network-outbound`

- File:line: `jinja2/runtime.py:212`
- Scanned dist: `jinja2-3.1.6-py3-none-any.whl` (`85ece4451f492d0c13c5dd7c13a64681a86afae63a5f347908daf103ce6d2f67`)
- Installed wheel: `jinja2-3.1.6-py3-none-any.whl` (`85ece4451f492d0c13c5dd7c13a64681a86afae63a5f347908daf103ce6d2f67`); line identical: same
- Match: `resolve(`
- Justification: runtime.py resolve() name match (template variable resolution); no network.

```text
    def resolve(self, key: str) -> t.Union[t.Any, "Undefined"]:
        """Look up a variable by name, or return an :class:`Undefined`
        object if the key is not found.
```

### 89. jinja2 3.1.6 · `capability-process-spawn`

- File:line: `jinja2/nodes.py:581`
- Scanned dist: `jinja2-3.1.6-py3-none-any.whl` (`85ece4451f492d0c13c5dd7c13a64681a86afae63a5f347908daf103ce6d2f67`)
- Installed wheel: `jinja2-3.1.6-py3-none-any.whl` (`85ece4451f492d0c13c5dd7c13a64681a86afae63a5f347908daf103ce6d2f67`); line identical: same
- Match: `eval(r`
- Justification: nodes.py eval() of a compiled constant expression during template optimisation.

```text
    complex values such as lists too.  Only constants with a safe
    representation (objects where ``eval(repr(x)) == x`` is true).
    """
```

### 90. joblib 1.3.2 · `capability-filesystem-delete`

- File:line: `joblib/_memmapping_reducer.py:91`
- Scanned dist: `joblib-1.3.2-py3-none-any.whl` (`ef4331c65f239985f3f2220ecc87db222f08fd22097a3dd5698f693875f8cbb9`)
- Installed wheel: `joblib-1.3.2-py3-none-any.whl` (`ef4331c65f239985f3f2220ecc87db222f08fd22097a3dd5698f693875f8cbb9`); line identical: same
- Match: `os.unlink(`
- Justification: _memmapping_reducer.py unlinks temporary memmap files it created.

```text
        try:
            os.unlink(filename)
            break
        except PermissionError:
```

### 91. joblib 1.3.2 · `capability-filesystem-read`

- File:line: `joblib/_store_backends.py:285`
- Scanned dist: `joblib-1.3.2-py3-none-any.whl` (`ef4331c65f239985f3f2220ecc87db222f08fd22097a3dd5698f693875f8cbb9`)
- Installed wheel: `joblib-1.3.2-py3-none-any.whl` (`ef4331c65f239985f3f2220ecc87db222f08fd22097a3dd5698f693875f8cbb9`); line identical: same
- Match: `.read(`
- Justification: _store_backends.py reads cached results from its cache directory.

```text
            with self._open_item(filename, 'rb') as f:
                return f.read().decode('utf-8')
        except:  # noqa: E722
            raise
```

### 92. joblib 1.3.2 · `capability-filesystem-write-executable`

- File:line: `joblib/_memmapping_reducer.py:393`
- Scanned dist: `joblib-1.3.2-py3-none-any.whl` (`ef4331c65f239985f3f2220ecc87db222f08fd22097a3dd5698f693875f8cbb9`)
- Installed wheel: `joblib-1.3.2-py3-none-any.whl` (`ef4331c65f239985f3f2220ecc87db222f08fd22097a3dd5698f693875f8cbb9`); line identical: same
- Match: `os.chmod(`
- Justification: _memmapping_reducer.py chmod on its temp folder.

```text
                os.makedirs(self._temp_folder)
                os.chmod(self._temp_folder, FOLDER_PERMISSIONS)
            except OSError as e:
                if e.errno != errno.EEXIST:
```

### 93. joblib 1.3.2 · `capability-network-outbound`

- File:line: `joblib/test/test_numpy_pickle.py:932`
- Scanned dist: `joblib-1.3.2-py3-none-any.whl` (`ef4331c65f239985f3f2220ecc87db222f08fd22097a3dd5698f693875f8cbb9`)
- Installed wheel: `joblib-1.3.2-py3-none-any.whl` (`ef4331c65f239985f3f2220ecc87db222f08fd22097a3dd5698f693875f8cbb9`); line identical: same
- Match: `socket.socket(socket.AF_INET, socket.SOCK_STREAM`
- Justification: test/test_numpy_pickle.py opens a socket in a test.

```text
    _ADDR = ("localhost", 12345)
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(_ADDR)
    listener.listen(1)
```

### 94. joblib 1.3.2 · `capability-process-schedule`

- File:line: `joblib/testing.py:72`
- Scanned dist: `joblib-1.3.2-py3-none-any.whl` (`ef4331c65f239985f3f2220ecc87db222f08fd22097a3dd5698f693875f8cbb9`)
- Installed wheel: `joblib-1.3.2-py3-none-any.whl` (`ef4331c65f239985f3f2220ecc87db222f08fd22097a3dd5698f693875f8cbb9`); line identical: same
- Match: `.Timer`
- Justification: testing.py threading.Timer for test timeouts.

```text
        if timeout is not None:
            terminate_timer = threading.Timer(timeout, terminate_process)
            terminate_timer.start()
            kill_timer = threading.Timer(2 * timeout, kill_process)
```

### 95. joblib 1.3.2 · `capability-process-spawn`

- File:line: `joblib/memory.py:204`
- Scanned dist: `joblib-1.3.2-py3-none-any.whl` (`ef4331c65f239985f3f2220ecc87db222f08fd22097a3dd5698f693875f8cbb9`)
- Installed wheel: `joblib-1.3.2-py3-none-any.whl` (`ef4331c65f239985f3f2220ecc87db222f08fd22097a3dd5698f693875f8cbb9`); line identical: same
- Match: `eval(r`
- Justification: memory.py eval() of a repr for function-signature hashing of cached functions.

```text
        instantiation based on the output of repr() on another instance.
        (namely eval(repr(memorized_instance)) works).

    argument_hash: str
```

### 96. jsonpointer 3.0.0 · `capability-network-outbound`

- File:line: `jsonpointer.py:112`
- Scanned dist: `jsonpointer-3.0.0-py2.py3-none-any.whl` (`13e088adc14fca8b6aa8177c044e12701e6ad4b28ff10e65f2267a90109c9942`)
- Installed wheel: `jsonpointer-3.0.0-py2.py3-none-any.whl` (`13e088adc14fca8b6aa8177c044e12701e6ad4b28ff10e65f2267a90109c9942`); line identical: same
- Match: `resolve(`
- Justification: jsonpointer.py resolve() name match (pointer resolution); no network.

```text
    pointer = JsonPointer(pointer)
    return pointer.resolve(doc, default)
```

### 97. jsonschema 4.25.1 · `capability-filesystem-read`

- File:line: `jsonschema/validators.py:1229`
- Scanned dist: `jsonschema-4.25.1-py3-none-any.whl` (`3fba0169e345c7175110351d456342c364814cfcf3b964ba4587f22915230a63`)
- Installed wheel: `jsonschema-4.25.1-py3-none-any.whl` (`3fba0169e345c7175110351d456342c364814cfcf3b964ba4587f22915230a63`); line identical: same
- Match: `.read(`
- Justification: validators.py reads a $ref target file for the RefResolver.

```text
            with urlopen(uri) as url:  # noqa: S310
                result = json.loads(url.read().decode("utf-8"))

        if self.cache_remote:
```

### 98. jsonschema 4.25.1 · `capability-network-download`

- File:line: `jsonschema/validators.py:1225`
- Scanned dist: `jsonschema-4.25.1-py3-none-any.whl` (`3fba0169e345c7175110351d456342c364814cfcf3b964ba4587f22915230a63`)
- Installed wheel: `jsonschema-4.25.1-py3-none-any.whl` (`3fba0169e345c7175110351d456342c364814cfcf3b964ba4587f22915230a63`); line identical: same
- Match: `requests.get(`
- Justification: validators.py requests.get() to fetch remote $ref schemas when the caller uses remote refs.

```text
            # json over http
            result = requests.get(uri).json()
        else:
            # Otherwise, pass off to urllib and assume utf-8
```

### 99. jsonschema 4.25.1 · `capability-network-outbound`

- File:line: `jsonschema/_legacy_keywords.py:255`
- Scanned dist: `jsonschema-4.25.1-py3-none-any.whl` (`3fba0169e345c7175110351d456342c364814cfcf3b964ba4587f22915230a63`)
- Installed wheel: `jsonschema-4.25.1-py3-none-any.whl` (`3fba0169e345c7175110351d456342c364814cfcf3b964ba4587f22915230a63`); line identical: same
- Match: `.lookup(`
- Justification: _legacy_keywords.py lookup() name match; no network.

```text
    if ref is not None:
        resolved = validator._resolver.lookup(ref)
        evaluated_indexes.extend(
            find_evaluated_item_indexes_by_schema(
```

### 100. jsonschema 4.25.1 · `capability-process-spawn`

- File:line: `jsonschema/tests/test_cli.py:888`
- Scanned dist: `jsonschema-4.25.1-py3-none-any.whl` (`3fba0169e345c7175110351d456342c364814cfcf3b964ba4587f22915230a63`)
- Installed wheel: `jsonschema-4.25.1-py3-none-any.whl` (`3fba0169e345c7175110351d456342c364814cfcf3b964ba4587f22915230a63`); line identical: same
- Match: `subprocess.check_output`
- Justification: tests/test_cli.py check_output of the jsonschema CLI in its tests.

```text
    def test_version(self):
        version = subprocess.check_output(
            [sys.executable, "-W", "ignore", "-m", "jsonschema", "--version"],
            stderr=subprocess.STDOUT,
```

### 101. jsonschema-specifications 2025.9.1 · `capability-filesystem-delete`

- File:line: `jsonschema_specifications/tests/test_jsonschema_specifications.py:41`
- Scanned dist: `jsonschema_specifications-2025.9.1-py3-none-any.whl` (`98802fee3a11ee76ecaca44429fda8a41bff98b00a0f2838151b113f210cc6fe`)
- Installed wheel: `jsonschema_specifications-2025.9.1-py3-none-any.whl` (`98802fee3a11ee76ecaca44429fda8a41bff98b00a0f2838151b113f210cc6fe`); line identical: same
- Match: `.unlink(`
- Justification: tests/test_jsonschema_specifications.py unlink() in a test.

```text
    finally:
        ignored.unlink()
```

### 102. krakenex 2.2.2 · `capability-filesystem-read`

- File:line: `krakenex-2.2.2/setup.py:6`
- Scanned dist: `krakenex-2.2.2.tar.gz` (`3f7553c3295ce03c79a47701f3949066a64ab5d8656f9e97d13cf6bf22eacf7a`)
- Installed wheel: `krakenex-2.2.2.tar.gz` (`3f7553c3295ce03c79a47701f3949066a64ab5d8656f9e97d13cf6bf22eacf7a`); line identical: same
- Match: `.read(`
- Justification: setup.py reads version/README at build time (sdist).

```text
exec(open('./krakenex/version.py').read())

def read(fname):
```

### 103. krakenex 2.2.2 · `capability-process-spawn`

- File:line: `krakenex-2.2.2/setup.py:6`
- Scanned dist: `krakenex-2.2.2.tar.gz` (`3f7553c3295ce03c79a47701f3949066a64ab5d8656f9e97d13cf6bf22eacf7a`)
- Installed wheel: `krakenex-2.2.2.tar.gz` (`3f7553c3295ce03c79a47701f3949066a64ab5d8656f9e97d13cf6bf22eacf7a`); line identical: same
- Match: `exec(o`
- Justification: setup.py exec(open('krakenex/version.py').read()) to obtain __version__ at build time.

```text
exec(open('./krakenex/version.py').read())

def read(fname):
```

### 104. loguru 0.7.3 · `capability-filesystem-delete`

- File:line: `loguru/_file_sink.py:67`
- Scanned dist: `loguru-0.7.3-py3-none-any.whl` (`31a33c10c8e1e10422bfd431aeb5d351c7cf7fa671e3c4df004162264b28220c`)
- Installed wheel: `loguru-0.7.3-py3-none-any.whl` (`31a33c10c8e1e10422bfd431aeb5d351c7cf7fa671e3c4df004162264b28220c`); line identical: same
- Match: `os.remove(`
- Justification: _file_sink.py os.remove() during log rotation/retention.

```text
        compress_function(path_in, path_out)
        os.remove(path_in)
```

### 105. loguru 0.7.3 · `capability-filesystem-read`

- File:line: `loguru/_logger.py:1528`
- Scanned dist: `loguru-0.7.3-py3-none-any.whl` (`31a33c10c8e1e10422bfd431aeb5d351c7cf7fa671e3c4df004162264b28220c`)
- Installed wheel: `loguru-0.7.3-py3-none-any.whl` (`31a33c10c8e1e10422bfd431aeb5d351c7cf7fa671e3c4df004162264b28220c`); line identical: same
- Match: `.read(`
- Justification: _logger.py reads a file passed to logger.parse().

```text
        >>> def recv_record_from_network(pipe):
        ...     record = pickle.loads(pipe.read())
        ...     level, message = record["level"], record["message"]
        ...     logger.patch(lambda r: r.update(record)).log(level, message)
```

### 106. numpy 1.26.3 · `capability-filesystem-delete`

- File:line: `numpy/core/tests/test_multiarray.py:5660`
- Scanned dist: `numpy-1.26.3-cp310-cp310-macosx_10_9_x86_64.whl` (`806dd64230dbbfaca8a27faa64e2f414bf1c6622ab78cc4264f7f5f028fee3bf`)
- Installed wheel: `numpy-1.26.3-cp311-cp311-manylinux_2_17_x86_64.manylinux2014_x86_64.whl` (`f25e2811a9c932e43943a2615e65fc487a0b6b49218899e62e426e7f0a57eeda`); line identical: same
- Match: `os.remove(`
- Justification: core/tests/test_multiarray.py removes a temp file in tests.

```text
        # Dup-ed file handle should be closed or remove will fail on Windows OS
        os.remove(tmp_filename)

        # Also make sure that we close the Python handle
```

### 107. numpy 1.26.3 · `capability-filesystem-read`

- File:line: `numpy/core/tests/test_cpu_features.py:21`
- Scanned dist: `numpy-1.26.3-cp310-cp310-macosx_10_9_x86_64.whl` (`806dd64230dbbfaca8a27faa64e2f414bf1c6622ab78cc4264f7f5f028fee3bf`)
- Installed wheel: `numpy-1.26.3-cp311-cp311-manylinux_2_17_x86_64.manylinux2014_x86_64.whl` (`f25e2811a9c932e43943a2615e65fc487a0b6b49218899e62e426e7f0a57eeda`); line identical: same
- Match: `.read(`
- Justification: core/tests/test_cpu_features.py reads /proc/cpuinfo in tests.

```text
        with open("/proc/cpuinfo") as fd:
            cpuinfo = fd.read(2048)
    except Exception as err:
        cpuinfo = str(err)
```

### 108. numpy 1.26.3 · `capability-filesystem-write-executable`

- File:line: `numpy/random/_examples/numba/extending_distributions.py:37`
- Scanned dist: `numpy-1.26.3-cp310-cp310-macosx_10_9_x86_64.whl` (`806dd64230dbbfaca8a27faa64e2f414bf1c6622ab78cc4264f7f5f028fee3bf`)
- Installed wheel: `numpy-1.26.3-cp311-cp311-manylinux_2_17_x86_64.manylinux2014_x86_64.whl` (`f25e2811a9c932e43943a2615e65fc487a0b6b49218899e62e426e7f0a57eeda`); line identical: same
- Match: `open('./distributions.dll`
- Justification: random/_examples/numba/extending_distributions.py example opening a DLL path; example code.

```text
if os.path.exists('./distributions.dll'):
    lib = ffi.dlopen('./distributions.dll')
elif os.path.exists('./libdistributions.so'):
    lib = ffi.dlopen('./libdistributions.so')
```

### 109. numpy 1.26.3 · `capability-network-outbound`

- File:line: `numpy/__init__.py:454`
- Scanned dist: `numpy-1.26.3-cp310-cp310-macosx_10_9_x86_64.whl` (`806dd64230dbbfaca8a27faa64e2f414bf1c6622ab78cc4264f7f5f028fee3bf`)
- Installed wheel: `numpy-1.26.3-cp311-cp311-manylinux_2_17_x86_64.manylinux2014_x86_64.whl` (`f25e2811a9c932e43943a2615e65fc487a0b6b49218899e62e426e7f0a57eeda`); line identical: same
- Match: `resolve(`
- Justification: __init__.py resolve() name match; no network.

```text
        from pathlib import Path
        return [str(Path(__file__).with_name("_pyinstaller").resolve())]

    # Remove symbols imported for internal use
```

### 110. numpy 1.26.3 · `capability-process-schedule`

- File:line: `numpy/ma/timer_comparison.py:439`
- Scanned dist: `numpy-1.26.3-cp310-cp310-macosx_10_9_x86_64.whl` (`806dd64230dbbfaca8a27faa64e2f414bf1c6622ab78cc4264f7f5f028fee3bf`)
- Installed wheel: `numpy-1.26.3-cp311-cp311-manylinux_2_17_x86_64.manylinux2014_x86_64.whl` (`f25e2811a9c932e43943a2615e65fc487a0b6b49218899e62e426e7f0a57eeda`); line identical: same
- Match: `.Timer`
- Justification: ma/timer_comparison.py timeit.Timer benchmark script.

```text
        func = 'tester.test_%i()' % i
        cur = timeit.Timer(func, setup_cur).repeat(nrepeat, nloop*10)
        cur = np.sort(cur)
        print("#%i" % i + 50*'.')
```

### 111. numpy 1.26.3 · `capability-process-spawn`

- File:line: `numpy/_pyinstaller/test_pyinstaller.py:34`
- Scanned dist: `numpy-1.26.3-cp310-cp310-macosx_10_9_x86_64.whl` (`806dd64230dbbfaca8a27faa64e2f414bf1c6622ab78cc4264f7f5f028fee3bf`)
- Installed wheel: `numpy-1.26.3-cp311-cp311-manylinux_2_17_x86_64.manylinux2014_x86_64.whl` (`f25e2811a9c932e43943a2615e65fc487a0b6b49218899e62e426e7f0a57eeda`); line identical: same
- Match: `subprocess.run`
- Justification: _pyinstaller/test_pyinstaller.py subprocess.run of pyinstaller in a test.

```text
    p = subprocess.run([str(exe)], check=True, stdout=subprocess.PIPE)
    assert p.stdout.strip() == b"I made it!"
```

### 112. packaging 25.0 · `capability-filesystem-read`

- File:line: `packaging/_elffile.py:92`
- Scanned dist: `packaging-25.0-py3-none-any.whl` (`29572ef2b1f17581046b3a2227d5c611fb25ec70ca1ba8554b24b0e69331a484`)
- Installed wheel: `packaging-25.0-py3-none-any.whl` (`29572ef2b1f17581046b3a2227d5c611fb25ec70ca1ba8554b24b0e69331a484`); line identical: same
- Match: `.read(`
- Justification: _elffile.py reads the interpreter ELF header to detect manylinux/musllinux.

```text
    def _read(self, fmt: str) -> tuple[int, ...]:
        return struct.unpack(fmt, self._f.read(struct.calcsize(fmt)))

    @property
```

### 113. packaging 25.0 · `capability-process-spawn`

- File:line: `packaging/_musllinux.py:52`
- Scanned dist: `packaging-25.0-py3-none-any.whl` (`29572ef2b1f17581046b3a2227d5c611fb25ec70ca1ba8554b24b0e69331a484`)
- Installed wheel: `packaging-25.0-py3-none-any.whl` (`29572ef2b1f17581046b3a2227d5c611fb25ec70ca1ba8554b24b0e69331a484`); line identical: same
- Match: `subprocess.run`
- Justification: _musllinux.py subprocess.run of the interpreter to read the musl version.

```text
        return None
    proc = subprocess.run([ld], stderr=subprocess.PIPE, text=True)
    return _parse_musl_version(proc.stderr)
```

### 114. pandas 2.1.1 · `capability-filesystem-delete`

- File:line: `pandas/_testing/contexts.py:141`
- Scanned dist: `pandas-2.1.1-cp310-cp310-macosx_10_9_x86_64.whl` (`58d997dbee0d4b64f3cb881a24f918b5f25dd64ddf31f467bb9b67ae4c63a1e4`)
- Installed wheel: `pandas-2.1.1-cp311-cp311-manylinux_2_17_x86_64.manylinux2014_x86_64.whl` (`dc3657869c7902810f32bd072f0740487f9e030c1a3ab03e0af093db35a9d14e`); line identical: same
- Match: `.unlink(`
- Justification: _testing/contexts.py unlinks temp files in test helpers.

```text
        if path.is_file():
            path.unlink()
```

### 115. pandas 2.1.1 · `capability-filesystem-read`

- File:line: `pandas/core/frame.py:3064`
- Scanned dist: `pandas-2.1.1-cp310-cp310-macosx_10_9_x86_64.whl` (`58d997dbee0d4b64f3cb881a24f918b5f25dd64ddf31f467bb9b67ae4c63a1e4`)
- Installed wheel: `pandas-2.1.1-cp311-cp311-manylinux_2_17_x86_64.manylinux2014_x86_64.whl` (`dc3657869c7902810f32bd072f0740487f9e030c1a3ab03e0af093db35a9d14e`); line identical: same
- Match: `.read(`
- Justification: core/frame.py reads a caller-supplied buffer (to/from IO).

```text
        0
        >>> content = b.read()  # doctest: +SKIP
        """
        from pandas.io.orc import to_orc
```

### 116. pandas 2.1.1 · `capability-filesystem-write-executable`

- File:line: `pandas/io/clipboard/__init__.py:491`
- Scanned dist: `pandas-2.1.1-cp310-cp310-macosx_10_9_x86_64.whl` (`58d997dbee0d4b64f3cb881a24f918b5f25dd64ddf31f467bb9b67ae4c63a1e4`)
- Installed wheel: `pandas-2.1.1-cp311-cp311-manylinux_2_17_x86_64.manylinux2014_x86_64.whl` (`dc3657869c7902810f32bd072f0740487f9e030c1a3ab03e0af093db35a9d14e`); line identical: same
- Match: `open(["clip.exe`
- Justification: io/clipboard/__init__.py opens clip.exe for Windows clipboard copy.

```text
        text = _stringifyText(text)  # Converts non-str values to str.
        with subprocess.Popen(["clip.exe"], stdin=subprocess.PIPE, close_fds=True) as p:
            p.communicate(input=text.encode(ENCODING))
```

### 117. pandas 2.1.1 · `capability-network-download`

- File:line: `pandas/core/missing.py:59`
- Scanned dist: `pandas-2.1.1-cp310-cp310-macosx_10_9_x86_64.whl` (`58d997dbee0d4b64f3cb881a24f918b5f25dd64ddf31f467bb9b67ae4c63a1e4`)
- Installed wheel: `pandas-2.1.1-cp311-cp311-manylinux_2_17_x86_64.manylinux2014_x86_64.whl` (`dc3657869c7902810f32bd072f0740487f9e030c1a3ab03e0af093db35a9d14e`); line identical: same
- Match: `Got (`
- Justification: core/missing.py error message text 'Got (' name match; no network.

```text
            raise ValueError(
                f"Length of 'value' does not match. Got ({len(value)}) "
                f" expected {length}"
            )
```

### 118. pandas 2.1.1 · `capability-network-outbound`

- File:line: `pandas/core/algorithms.py:1633`
- Scanned dist: `pandas-2.1.1-cp310-cp310-macosx_10_9_x86_64.whl` (`58d997dbee0d4b64f3cb881a24f918b5f25dd64ddf31f467bb9b67ae4c63a1e4`)
- Installed wheel: `pandas-2.1.1-cp311-cp311-manylinux_2_17_x86_64.manylinux2014_x86_64.whl` (`dc3657869c7902810f32bd072f0740487f9e030c1a3ab03e0af093db35a9d14e`); line identical: same
- Match: `.lookup(`
- Justification: core/algorithms.py hashtable lookup() name match; no network.

```text
        t.map_locations(values)
        sorter = ensure_platform_int(t.lookup(ordered))

    if use_na_sentinel:
```

### 119. pandas 2.1.1 · `capability-process-spawn`

- File:line: `pandas/_version.py:90`
- Scanned dist: `pandas-2.1.1-cp310-cp310-macosx_10_9_x86_64.whl` (`58d997dbee0d4b64f3cb881a24f918b5f25dd64ddf31f467bb9b67ae4c63a1e4`)
- Installed wheel: `pandas-2.1.1-cp311-cp311-manylinux_2_17_x86_64.manylinux2014_x86_64.whl` (`dc3657869c7902810f32bd072f0740487f9e030c1a3ab03e0af093db35a9d14e`); line identical: same
- Match: `subprocess.Popen`
- Justification: _version.py Popen('git') for versioneer when run from a checkout.

```text
            # remember shell=False, so use git.cmd on windows, not just git
            process = subprocess.Popen(
                [command] + args,
                cwd=cwd,
```

### 120. pandas 2.1.1 · `capability-runtime-clipboard`

- File:line: `pandas/core/generic.py:3160`
- Scanned dist: `pandas-2.1.1-cp310-cp310-macosx_10_9_x86_64.whl` (`58d997dbee0d4b64f3cb881a24f918b5f25dd64ddf31f467bb9b67ae4c63a1e4`)
- Installed wheel: `pandas-2.1.1-cp311-cp311-manylinux_2_17_x86_64.manylinux2014_x86_64.whl` (`dc3657869c7902810f32bd072f0740487f9e030c1a3ab03e0af093db35a9d14e`); line identical: same
- Match: `pyperclip.copy(`
- Justification: core/generic.py DataFrame.to_clipboard via pyperclip; only on explicit call.

```text
           html = df.style.to_html()
           pyperclip.copy(html)
        """
        from pandas.io import clipboards
```

### 121. prometheus-client 0.23.1 · `capability-filesystem-delete`

- File:line: `prometheus_client/exposition.py:473`
- Scanned dist: `prometheus_client-0.23.1-py3-none-any.whl` (`dd1913e6e76b59cfe44e7a4b83e01afc9873c1bdfd2ed8739f1e76aeca115f99`)
- Installed wheel: `prometheus_client-0.23.1-py3-none-any.whl` (`dd1913e6e76b59cfe44e7a4b83e01afc9873c1bdfd2ed8739f1e76aeca115f99`); line identical: same
- Match: `os.remove(`
- Justification: exposition.py removes the temp file used for atomic textfile writes.

```text
        if os.path.exists(tmppath):
            os.remove(tmppath)
        raise
```

### 122. prometheus-client 0.23.1 · `capability-filesystem-read`

- File:line: `prometheus_client/mmap_dict.py:89`
- Scanned dist: `prometheus_client-0.23.1-py3-none-any.whl` (`dd1913e6e76b59cfe44e7a4b83e01afc9873c1bdfd2ed8739f1e76aeca115f99`)
- Installed wheel: `prometheus_client-0.23.1-py3-none-any.whl` (`dd1913e6e76b59cfe44e7a4b83e01afc9873c1bdfd2ed8739f1e76aeca115f99`); line identical: same
- Match: `.read(`
- Justification: mmap_dict.py reads multiprocess metric mmap files.

```text
...           # how much of the file (which is preallocated to _INITIAL_MMAP_SIZE bytes) is occupied.
            data = infp.read(mmap.PAGESIZE)
            used = _unpack_integer(data, 0)[0]
            if used > len(data):  # Then read in the rest, i...
```

### 123. prometheus-client 0.23.1 · `capability-process-spawn`

- File:line: `prometheus_client/decorator.py:195`
- Scanned dist: `prometheus_client-0.23.1-py3-none-any.whl` (`dd1913e6e76b59cfe44e7a4b83e01afc9873c1bdfd2ed8739f1e76aeca115f99`)
- Installed wheel: `prometheus_client-0.23.1-py3-none-any.whl` (`dd1913e6e76b59cfe44e7a4b83e01afc9873c1bdfd2ed8739f1e76aeca115f99`); line identical: same
- Match: `exec(c`
- Justification: decorator.py exec() of a generated wrapper function (vendored decorator module).

```text
            code = compile(src, filename, 'single')
            exec(code, evaldict)
        except:
            print('Error in generated code:', file=sys.stderr)
```

### 124. psutil 7.1.3 · `capability-filesystem-delete`

- File:line: `psutil/tests/test_linux.py:1452`
- Scanned dist: `psutil-7.1.3-cp313-cp313t-macosx_10_13_x86_64.whl` (`0005da714eee687b4b8decd3d6cc7c6db36215c9e74e5ad2264b90c3df7d92dc`)
- Installed wheel: `psutil-7.1.3-cp36-abi3-manylinux2010_x86_64.manylinux_2_12_x86_64.manylinux_2_28_x86_64.whl` (`3bb428f9f05c1225a558f53e30ccbad9930b11c3fc206836242de1091d3e7dd3`); line identical: same
- Match: `shutil.rmtree(`
- Justification: tests/test_linux.py rmtree in tests.

```text
        finally:
            shutil.rmtree(my_procfs)
            reload_module(psutil)
```

### 125. psutil 7.1.3 · `capability-filesystem-read`

- File:line: `psutil/_common.py:801`
- Scanned dist: `psutil-7.1.3-cp313-cp313t-macosx_10_13_x86_64.whl` (`0005da714eee687b4b8decd3d6cc7c6db36215c9e74e5ad2264b90c3df7d92dc`)
- Installed wheel: `psutil-7.1.3-cp36-abi3-manylinux2010_x86_64.manylinux_2_12_x86_64.manylinux_2_28_x86_64.whl` (`3bb428f9f05c1225a558f53e30ccbad9930b11c3fc206836242de1091d3e7dd3`); line identical: same
- Match: `.read(`
- Justification: _common.py reads /proc files, psutil's purpose.

```text
        with _open(fname) as f:
            return f.read()
    else:
        try:
```

### 126. psutil 7.1.3 · `capability-filesystem-write-executable`

- File:line: `psutil/tests/__init__.py:935`
- Scanned dist: `psutil-7.1.3-cp313-cp313t-macosx_10_13_x86_64.whl` (`0005da714eee687b4b8decd3d6cc7c6db36215c9e74e5ad2264b90c3df7d92dc`)
- Installed wheel: `psutil-7.1.3-cp36-abi3-manylinux2010_x86_64.manylinux_2_12_x86_64.manylinux_2_28_x86_64.whl` (`3bb428f9f05c1225a558f53e30ccbad9930b11c3fc206836242de1091d3e7dd3`); line identical: same
- Match: `os.chmod(`
- Justification: tests/__init__.py chmod in test helpers.

```text
        st = os.stat(path)
        os.chmod(path, st.st_mode | stat.S_IEXEC)
    return path
```

### 127. psutil 7.1.3 · `capability-network-outbound`

- File:line: `psutil/_common.py:530`
- Scanned dist: `psutil-7.1.3-cp313-cp313t-macosx_10_13_x86_64.whl` (`0005da714eee687b4b8decd3d6cc7c6db36215c9e74e5ad2264b90c3df7d92dc`)
- Installed wheel: `psutil-7.1.3-cp36-abi3-manylinux2010_x86_64.manylinux_2_12_x86_64.manylinux_2_28_x86_64.whl` (`3bb428f9f05c1225a558f53e30ccbad9930b11c3fc206836242de1091d3e7dd3`); line identical: same
- Match: `socket.socket(AF_INET6, socket.SOCK_STREAM`
- Justification: _common.py AF_INET6 socket probe for IPv6 support.

```text
    try:
        with socket.socket(AF_INET6, socket.SOCK_STREAM) as sock:
            sock.bind(("::1", 0))
        return True
```

### 128. psutil 7.1.3 · `capability-process-spawn`

- File:line: `psutil/__init__.py:1416`
- Scanned dist: `psutil-7.1.3-cp313-cp313t-macosx_10_13_x86_64.whl` (`0005da714eee687b4b8decd3d6cc7c6db36215c9e74e5ad2264b90c3df7d92dc`)
- Installed wheel: `psutil-7.1.3-cp36-abi3-manylinux2010_x86_64.manylinux_2_12_x86_64.manylinux_2_28_x86_64.whl` (`3bb428f9f05c1225a558f53e30ccbad9930b11c3fc206836242de1091d3e7dd3`); line identical: same
- Match: `subprocess.Popen`
- Justification: __init__.py psutil.Popen wrapper of subprocess.Popen (public API).

```text
        # https://github.com/giampaolo/psutil/issues/193
        self.__subproc = subprocess.Popen(*args, **kwargs)
        self._init(self.__subproc.pid, _ignore_nsp=True)
```

### 129. pycparser 2.23 · `capability-filesystem-read`

- File:line: `pycparser/__init__.py:89`
- Scanned dist: `pycparser-2.23-py3-none-any.whl` (`e5c6e8d3fbad53479cab09ac03729e0a9faf2bee3db8208a550daf5af81a5934`)
- Installed wheel: `pycparser-2.23-py3-none-any.whl` (`e5c6e8d3fbad53479cab09ac03729e0a9faf2bee3db8208a550daf5af81a5934`); line identical: same
- Match: `.read(`
- Justification: __init__.py parse_file() reads the C file the caller passes.

```text
        with io.open(filename, encoding=encoding) as f:
            text = f.read()

    if parser is None:
```

### 130. pycparser 2.23 · `capability-process-spawn`

- File:line: `pycparser/ply/cpp.py:600`
- Scanned dist: `pycparser-2.23-py3-none-any.whl` (`e5c6e8d3fbad53479cab09ac03729e0a9faf2bee3db8208a550daf5af81a5934`)
- Installed wheel: `pycparser-2.23-py3-none-any.whl` (`e5c6e8d3fbad53479cab09ac03729e0a9faf2bee3db8208a550daf5af81a5934`); line identical: same
- Match: `eval(e`
- Justification: ply/cpp.py eval() of preprocessor #if expressions in the vendored PLY cpp.

```text
        try:
            result = eval(expr)
        except Exception:
            self.error(self.source,tokens[0].lineno,"Couldn't evaluate expression")
```

### 131. pycryptodome 3.23.0 · `capability-filesystem-read`

- File:line: `Crypto/Hash/KMAC128.py:84`
- Scanned dist: `pycryptodome-3.23.0-cp27-cp27m-macosx_10_9_x86_64.whl` (`a176b79c49af27d7f6c12e4b178b0824626f40a7b9fed08f712291b6d54bf566`)
- Installed wheel: `pycryptodome-3.23.0-cp37-abi3-manylinux_2_17_x86_64.manylinux2014_x86_64.whl` (`c8987bd3307a39bc03df5c8e0e3d8be0c4c3518b7f044b0f4c15d1aa78f52575`); line identical: same
- Match: `.read(`
- Justification: Hash/KMAC128.py .read() name match on the XOF read() API; no file I/O.

```text
            self._cshake.update(_right_encode(self.digest_size * 8))
            self._mac = self._cshake.read(self.digest_size)

        return self._mac
```

### 132. pycryptodome 3.23.0 · `capability-filesystem-write-executable`

- File:line: `Crypto/SelfTest/Cipher/test_AES.py:1104`
- Scanned dist: `pycryptodome-3.23.0-cp27-cp27m-macosx_10_9_x86_64.whl` (`a176b79c49af27d7f6c12e4b178b0824626f40a7b9fed08f712291b6d54bf566`)
- Installed wheel: `pycryptodome-3.23.0-cp37-abi3-manylinux_2_17_x86_64.manylinux2014_x86_64.whl` (`c8987bd3307a39bc03df5c8e0e3d8be0c4c3518b7f044b0f4c15d1aa78f52575`); line identical: same
- Match: `0755`
- Justification: SelfTest/Cipher/test_AES.py literal '0755' in a test vector.

```text
        'ecb-tbl-256: I=92'),
    ('<hex 32 chars elided>', '<hex 32 chars elided>',
        '<hex 64 chars elided>',
        'ecb-tbl-256: I=93'),
```

### 133. pydantic 2.7.0 · `capability-filesystem-delete`

- File:line: `pydantic/types.py:1319`
- Scanned dist: `pydantic-2.7.0-py3-none-any.whl` (`9dee74a271705f14f9a1567671d144a851c675b072736f0a7b2608fd9e495352`)
- Installed wheel: `pydantic-2.7.0-py3-none-any.whl` (`9dee74a271705f14f9a1567671d144a851c675b072736f0a7b2608fd9e495352`); line identical: same
- Match: `.unlink(`
- Justification: types.py unlink() name match in path-type validation helpers.

```text
    '''
path.unlink()

try:
```

### 134. pydantic 2.7.0 · `capability-filesystem-read`

- File:line: `pydantic/mypy.py:283`
- Scanned dist: `pydantic-2.7.0-py3-none-any.whl` (`9dee74a271705f14f9a1567671d144a851c675b072736f0a7b2608fd9e495352`)
- Installed wheel: `pydantic-2.7.0-py3-none-any.whl` (`9dee74a271705f14f9a1567671d144a851c675b072736f0a7b2608fd9e495352`); line identical: same
- Match: `.read(`
- Justification: mypy.py reads mypy config for the pydantic mypy plugin.

```text
            plugin_config = ConfigParser()
            plugin_config.read(options.config_file)
            for key in self.__slots__:
                setting = plugin_config.getboolean(CONFIGFILE_KEY, key, fallback=False)
```

### 135. pydantic 2.7.0 · `capability-network-outbound`

- File:line: `pydantic/version.py:56`
- Scanned dist: `pydantic-2.7.0-py3-none-any.whl` (`9dee74a271705f14f9a1567671d144a851c675b072736f0a7b2608fd9e495352`)
- Installed wheel: `pydantic-2.7.0-py3-none-any.whl` (`9dee74a271705f14f9a1567671d144a851c675b072736f0a7b2608fd9e495352`); line identical: same
- Match: `resolve(`
- Justification: version.py resolve() name match; no network.

```text
        'pydantic-core build': getattr(pdc, 'build_info', None) or pdc.build_profile,
        'install path': Path(__file__).resolve().parent,
        'python version': sys.version,
        'platform': platform.platform(),
```

### 136. pydantic 2.7.0 · `capability-process-spawn`

- File:line: `pydantic/_internal/_git.py:16`
- Scanned dist: `pydantic-2.7.0-py3-none-any.whl` (`9dee74a271705f14f9a1567671d144a851c675b072736f0a7b2608fd9e495352`)
- Installed wheel: `pydantic-2.7.0-py3-none-any.whl` (`9dee74a271705f14f9a1567671d144a851c675b072736f0a7b2608fd9e495352`); line identical: same
- Match: `subprocess.check_output`
- Justification: _internal/_git.py check_output('git') only for version_info() when run from a checkout.

```text
    try:
        subprocess.check_output(['git', '--help'])
        return True
    except subprocess.CalledProcessError:
```

### 137. pyjwt 2.15.1 · `capability-network-outbound`

- File:line: `jwt/jwks_client.py:24`
- Scanned dist: `pyjwt-2.15.1-py3-none-any.whl` (`42d59d631f7768a1028a64c7ff581a9bf7519804daf91fc5b6c56e30eec5e193`)
- Installed wheel: `pyjwt-2.15.1-py3-none-any.whl` (`42d59d631f7768a1028a64c7ff581a9bf7519804daf91fc5b6c56e30eec5e193`); line identical: same
- Match: `urllib.request.Request`
- Justification: jwks_client.py urllib.request.Request to fetch a JWKS URL the caller configures.

```text
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
```

### 138. pyjwt 2.15.1 · `capability-process-spawn`

- File:line: `jwt/help.py:22`
- Scanned dist: `pyjwt-2.15.1-py3-none-any.whl` (`42d59d631f7768a1028a64c7ff581a9bf7519804daf91fc5b6c56e30eec5e193`)
- Installed wheel: `pyjwt-2.15.1-py3-none-any.whl` (`42d59d631f7768a1028a64c7ff581a9bf7519804daf91fc5b6c56e30eec5e193`); line identical: same
- Match: `system(`
- Justification: help.py platform.system() name match ('system(') in the diagnostics helper.

```text
        platform_info = {
            "system": platform.system(),
            "release": platform.release(),
        }
```

### 139. pykrakenapi 0.3.2 · `capability-filesystem-read`

- File:line: `pykrakenapi-0.3.2/setup.py:29`
- Scanned dist: `pykrakenapi-0.3.2.tar.gz` (`2b5eca65397902769a2b9a95c549d0a061f1cd6ce0e012e034b719a805f7c5b6`)
- Installed wheel: `pykrakenapi-0.3.2.tar.gz` (`2b5eca65397902769a2b9a95c549d0a061f1cd6ce0e012e034b719a805f7c5b6`); line identical: same
- Match: `.read(`
- Justification: setup.py reads README at build time (sdist).

```text
    description=("A Python implementation of the Kraken API."),
    long_description=open('README.rst').read(),
    python_requires='>=3',
    install_requires=['krakenex>=2.0.0',
```

### 140. python-binance 1.0.21 · `capability-filesystem-read`

- File:line: `binance/client.py:210`
- Scanned dist: `python_binance-1.0.21-py2.py3-none-any.whl` (`007f4f634c29ba63d61762e0af1a39cdf36062d4a0f231854ea3cb2cc233248d`)
- Installed wheel: `python_binance-1.0.21-py2.py3-none-any.whl` (`007f4f634c29ba63d61762e0af1a39cdf36062d4a0f231854ea3cb2cc233248d`); line identical: same
- Match: `.read(`
- Justification: client.py reads a caller-supplied private key file for RSA/Ed25519 API signing.

```text
            with open(private_key, "r") as f:
                private_key = f.read()
        if len(private_key) > 120:
            self._is_rsa = True
```

### 141. python-dateutil 2.9.0.post0 · `capability-filesystem-delete`

- File:line: `dateutil/zoneinfo/rebuild.py:38`
- Scanned dist: `python_dateutil-2.9.0.post0-py2.py3-none-any.whl` (`a8b2bc7bffae282281c8140a97d3aa9c14da0b136dfe83f850eea9a5f7470427`)
- Installed wheel: `python_dateutil-2.9.0.post0-py2.py3-none-any.whl` (`a8b2bc7bffae282281c8140a97d3aa9c14da0b136dfe83f850eea9a5f7470427`); line identical: same
- Match: `shutil.rmtree(`
- Justification: zoneinfo/rebuild.py rmtree of its temp dir when rebuilding the bundled tz tarball (maintainer tool).

```text
    finally:
        shutil.rmtree(tmpdir)
```

### 142. python-dateutil 2.9.0.post0 · `capability-filesystem-read`

- File:line: `dateutil/parser/_parser.py:106`
- Scanned dist: `python_dateutil-2.9.0.post0-py2.py3-none-any.whl` (`a8b2bc7bffae282281c8140a97d3aa9c14da0b136dfe83f850eea9a5f7470427`)
- Installed wheel: `python_dateutil-2.9.0.post0-py2.py3-none-any.whl` (`a8b2bc7bffae282281c8140a97d3aa9c14da0b136dfe83f850eea9a5f7470427`); line identical: same
- Match: `.read(`
- Justification: parser/_parser.py reads from a caller-supplied stream.

```text
            else:
                nextchar = self.instream.read(1)
                while nextchar == '\x00':
                    nextchar = self.instream.read(1)
```

### 143. python-dotenv 1.2.2 · `capability-filesystem-delete`

- File:line: `dotenv/main.py:186`
- Scanned dist: `python_dotenv-1.2.2-py3-none-any.whl` (`1d8214789a24de455a8b8bd8ae6fe3c6b69a5e3d64aa8a8e5d68e694bbcb285a`)
- Installed wheel: `python_dotenv-1.2.2-py3-none-any.whl` (`1d8214789a24de455a8b8bd8ae6fe3c6b69a5e3d64aa8a8e5d68e694bbcb285a`); line identical: same
- Match: `.unlink(`
- Justification: main.py unlinks the temp file after rewriting .env (set_key/unset_key).

```text
        except BaseException:
            dest_path.unlink(missing_ok=True)
            raise
    else:
```

### 144. python-dotenv 1.2.2 · `capability-filesystem-read`

- File:line: `dotenv/parser.py:71`
- Scanned dist: `python_dotenv-1.2.2-py3-none-any.whl` (`1d8214789a24de455a8b8bd8ae6fe3c6b69a5e3d64aa8a8e5d68e694bbcb285a`)
- Installed wheel: `python_dotenv-1.2.2-py3-none-any.whl` (`1d8214789a24de455a8b8bd8ae6fe3c6b69a5e3d64aa8a8e5d68e694bbcb285a`); line identical: same
- Match: `.read(`
- Justification: parser.py reads the .env stream, its purpose.

```text
    def __init__(self, stream: IO[str]) -> None:
        self.string = stream.read()
        self.position = Position.start()
        self.mark = Position.start()
```

### 145. python-dotenv 1.2.2 · `capability-filesystem-write-executable`

- File:line: `dotenv/main.py:182`
- Scanned dist: `python_dotenv-1.2.2-py3-none-any.whl` (`1d8214789a24de455a8b8bd8ae6fe3c6b69a5e3d64aa8a8e5d68e694bbcb285a`)
- Installed wheel: `python_dotenv-1.2.2-py3-none-any.whl` (`1d8214789a24de455a8b8bd8ae6fe3c6b69a5e3d64aa8a8e5d68e694bbcb285a`); line identical: same
- Match: `os.chmod(`
- Justification: main.py chmod to preserve the original .env mode on rewrite.

```text
            if original_mode is not None:
                os.chmod(dest_path, original_mode)

            os.replace(dest_path, path)
```

### 146. python-dotenv 1.2.2 · `capability-network-outbound`

- File:line: `dotenv/main.py:307`
- Scanned dist: `python_dotenv-1.2.2-py3-none-any.whl` (`1d8214789a24de455a8b8bd8ae6fe3c6b69a5e3d64aa8a8e5d68e694bbcb285a`)
- Installed wheel: `python_dotenv-1.2.2-py3-none-any.whl` (`1d8214789a24de455a8b8bd8ae6fe3c6b69a5e3d64aa8a8e5d68e694bbcb285a`); line identical: same
- Match: `resolve(`
- Justification: main.py resolve() name match (variable interpolation); no network.

```text
                env.update(os.environ)  # type: ignore
            result = "".join(atom.resolve(env) for atom in atoms)

        new_values[name] = result
```

### 147. python-dotenv 1.2.2 · `capability-process-spawn`

- File:line: `dotenv/cli.py:236`
- Scanned dist: `python_dotenv-1.2.2-py3-none-any.whl` (`1d8214789a24de455a8b8bd8ae6fe3c6b69a5e3d64aa8a8e5d68e694bbcb285a`)
- Installed wheel: `python_dotenv-1.2.2-py3-none-any.whl` (`1d8214789a24de455a8b8bd8ae6fe3c6b69a5e3d64aa8a8e5d68e694bbcb285a`); line identical: same
- Match: `os.exec`
- Justification: cli.py os.execvpe for `dotenv run <cmd>`; CLI-only.

```text
    else:
        os.execvpe(command[0], args=command, env=cmd_env)
```

### 148. pytz 2025.2 · `capability-filesystem-read`

- File:line: `pytz/__init__.py:382`
- Scanned dist: `pytz-2025.2-py2.py3-none-any.whl` (`5ddf76296dd8c44c26eb8f4b6f35488f3ccbf6fbbd7adee0b7262d43f0ec2f00`)
- Installed wheel: `pytz-2025.2-py2.py3-none-any.whl` (`5ddf76296dd8c44c26eb8f4b6f35488f3ccbf6fbbd7adee0b7262d43f0ec2f00`); line identical: same
- Match: `.readlines(`
- Justification: __init__.py readlines() of the bundled zone.tab.

```text
        try:
            for line in zone_tab.readlines():
                line = line.decode('UTF-8')
                if line.startswith('#'):
```

### 149. pyyaml 6.0.3 · `capability-filesystem-read`

- File:line: `yaml/reader.py:178`
- Scanned dist: `pyyaml-6.0.3-cp310-cp310-macosx_10_13_x86_64.whl` (`214ed4befebe12df36bcc8bc2b64b396ca31be9304b8f59e25c11cf94a4c033b`)
- Installed wheel: `pyyaml-6.0.3-cp311-cp311-manylinux2014_x86_64.manylinux_2_17_x86_64.manylinux_2_28_x86_64.whl` (`b8bb0864c5a28024fac8a632c443c87c5aa6f215c0b126c449ae1a150412f31d`); line identical: same
- Match: `.read(`
- Justification: reader.py reads the YAML stream.

```text
    def update_raw(self, size=4096):
        data = self.stream.read(size)
        if self.raw_buffer is None:
            self.raw_buffer = data
```

### 150. pyyaml 6.0.3 · `capability-network-outbound`

- File:line: `yaml/composer.py:92`
- Scanned dist: `pyyaml-6.0.3-cp310-cp310-macosx_10_13_x86_64.whl` (`214ed4befebe12df36bcc8bc2b64b396ca31be9304b8f59e25c11cf94a4c033b`)
- Installed wheel: `pyyaml-6.0.3-cp311-cp311-manylinux2014_x86_64.manylinux_2_17_x86_64.manylinux_2_28_x86_64.whl` (`b8bb0864c5a28024fac8a632c443c87c5aa6f215c0b126c449ae1a150412f31d`); line identical: same
- Match: `resolve(`
- Justification: composer.py resolve() name match (tag resolution); no network.

```text
        if tag is None or tag == '!':
            tag = self.resolve(ScalarNode, event.value, event.implicit)
        node = ScalarNode(tag, event.value,
                event.start_mark, event.end_mark, style=event.style)
```

### 151. qrcode 8.2 · `capability-filesystem-read`

- File:line: `qrcode/console_scripts.py:109`
- Scanned dist: `qrcode-8.2-py3-none-any.whl` (`16e64e0716c14960108e85d853062c9e8bba5ca8252c0b4d0231b9df4060ff4f`)
- Installed wheel: `qrcode-8.2-py3-none-any.whl` (`16e64e0716c14960108e85d853062c9e8bba5ca8252c0b4d0231b9df4060ff4f`); line identical: same
- Match: `.read(`
- Justification: console_scripts.py reads stdin/data for the qr CLI.

```text
    else:
        data = sys.stdin.buffer.read()
    if opts.optimize is None:
        qr.add_data(data)
```

### 152. redis 5.0.1 · `capability-filesystem-read`

- File:line: `redis/cluster.py:2160`
- Scanned dist: `redis-5.0.1-py3-none-any.whl` (`ed4802971884ae19d640775ba3b03aa2e7bd5e8fb8dfaed2decce4d0fc48391f`)
- Installed wheel: `redis-5.0.1-py3-none-any.whl` (`ed4802971884ae19d640775ba3b03aa2e7bd5e8fb8dfaed2decce4d0fc48391f`); line identical: same
- Match: `.read(`
- Justification: cluster.py .read() name match on a response/pipeline read.

```text
        for n in node_commands:
            n.read()

        # release all of the redis connections we allocated earlier
```

### 153. redis 5.0.1 · `capability-network-download`

- File:line: `redis/ocsp.py:271`
- Scanned dist: `redis-5.0.1-py3-none-any.whl` (`ed4802971884ae19d640775ba3b03aa2e7bd5e8fb8dfaed2decce4d0fc48391f`)
- Installed wheel: `redis-5.0.1-py3-none-any.whl` (`ed4802971884ae19d640775ba3b03aa2e7bd5e8fb8dfaed2decce4d0fc48391f`); line identical: same
- Match: `requests.get(`
- Justification: ocsp.py requests.get() of the certificate's OCSP responder when OCSP stapling checks are enabled.

```text
        r = requests.get(issuer_url)
        if not r.ok:
            raise ConnectionError("failed to fetch issuer certificate")
```

### 154. redis 5.0.1 · `capability-network-outbound`

- File:line: `redis/cluster.py:1260`
- Scanned dist: `redis-5.0.1-py3-none-any.whl` (`ed4802971884ae19d640775ba3b03aa2e7bd5e8fb8dfaed2decce4d0fc48391f`)
- Installed wheel: `redis-5.0.1-py3-none-any.whl` (`ed4802971884ae19d640775ba3b03aa2e7bd5e8fb8dfaed2decce4d0fc48391f`); line identical: same
- Match: `socket.gethostbyname`
- Justification: cluster.py socket.gethostbyname() for cluster node address resolution.

```text
        if host == "localhost":
            host = socket.gethostbyname(host)

        self.host = host
```

### 155. redis 5.0.1 · `capability-process-spawn`

- File:line: `redis/cluster.py:2254`
- Scanned dist: `redis-5.0.1-py3-none-any.whl` (`ed4802971884ae19d640775ba3b03aa2e7bd5e8fb8dfaed2decce4d0fc48391f`)
- Installed wheel: `redis-5.0.1-py3-none-any.whl` (`ed4802971884ae19d640775ba3b03aa2e7bd5e8fb8dfaed2decce4d0fc48391f`); line identical: same
- Match: `eval(s`
- Justification: cluster.py eval() name match on Redis EVAL (Lua script command); no local code execution.

```text
    def eval(self):
        """ """
        raise RedisClusterException("method eval() is not implemented")
```

### 156. referencing 0.37.0 · `capability-network-outbound`

- File:line: `referencing/_core.py:695`
- Scanned dist: `referencing-0.37.0-py3-none-any.whl` (`381329a9f99628c9069361716891d34ad94af76e461dcb0335825aecc7692231`)
- Installed wheel: `referencing-0.37.0-py3-none-any.whl` (`381329a9f99628c9069361716891d34ad94af76e461dcb0335825aecc7692231`); line identical: same
- Match: `resolve(`
- Justification: _core.py resolve() name match (reference resolution); no network.

```text
            resolver = self._evolve(registry=retrieved.registry, base_uri=uri)
            return retrieved.value.resolve(resolver=resolver)

        resolver = self._evolve(registry=retrieved.registry, base_uri=uri)
```

### 157. requests 2.33.0 · `capability-filesystem-delete`

- File:line: `requests/utils.py:304`
- Scanned dist: `requests-2.33.0-py3-none-any.whl` (`3324635456fa185245e24865e810cecec7b4caf933d7eb133dcde67d48cee69b`)
- Installed wheel: `requests-2.33.0-py3-none-any.whl` (`3324635456fa185245e24865e810cecec7b4caf933d7eb133dcde67d48cee69b`); line identical: same
- Match: `os.remove(`
- Justification: utils.py os.remove() of an extracted temp CA bundle.

```text
    except BaseException:
        os.remove(tmp_name)
        raise
```

### 158. requests 2.33.0 · `capability-filesystem-read`

- File:line: `requests/models.py:193`
- Scanned dist: `requests-2.33.0-py3-none-any.whl` (`3324635456fa185245e24865e810cecec7b4caf933d7eb133dcde67d48cee69b`)
- Installed wheel: `requests-2.33.0-py3-none-any.whl` (`3324635456fa185245e24865e810cecec7b4caf933d7eb133dcde67d48cee69b`); line identical: same
- Match: `.read(`
- Justification: models.py reads the response/body stream.

```text
            elif hasattr(fp, "read"):
                fdata = fp.read()
            elif fp is None:
                continue
```

### 159. requests 2.33.0 · `capability-process-spawn`

- File:line: `requests/help.py:70`
- Scanned dist: `requests-2.33.0-py3-none-any.whl` (`3324635456fa185245e24865e810cecec7b4caf933d7eb133dcde67d48cee69b`)
- Installed wheel: `requests-2.33.0-py3-none-any.whl` (`3324635456fa185245e24865e810cecec7b4caf933d7eb133dcde67d48cee69b`); line identical: same
- Match: `system(`
- Justification: help.py platform.system() name match in `python -m requests.help`.

```text
        platform_info = {
            "system": platform.system(),
            "release": platform.release(),
        }
```

### 160. scikit-learn 1.5.2 · `capability-filesystem-delete`

- File:line: `sklearn/cluster/tests/test_hierarchical.py:207`
- Scanned dist: `scikit_learn-1.5.2-cp310-cp310-macosx_10_9_x86_64.whl` (`299406827fb9a4f862626d0fe6c122f5f87f8910b86fe5daa4c32dcd742139b6`)
- Installed wheel: `scikit_learn-1.5.2-cp311-cp311-manylinux_2_17_x86_64.manylinux2014_x86_64.whl` (`f8b0ccd4a902836493e026c03256e8b206656f91fbcc4fde28c57a5b752561f1`); line identical: same
- Match: `shutil.rmtree(`
- Justification: cluster/tests/test_hierarchical.py rmtree in a test.

```text
        finally:
            shutil.rmtree(tempdir)
        # Turn caching off now
        clustering = AgglomerativeClustering(
```

### 161. scikit-learn 1.5.2 · `capability-filesystem-read`

- File:line: `sklearn/_build_utils/__init__.py:104`
- Scanned dist: `scikit_learn-1.5.2-cp310-cp310-macosx_10_9_x86_64.whl` (`299406827fb9a4f862626d0fe6c122f5f87f8910b86fe5daa4c32dcd742139b6`)
- Installed wheel: `scikit_learn-1.5.2-cp311-cp311-manylinux_2_17_x86_64.manylinux2014_x86_64.whl` (`f8b0ccd4a902836493e026c03256e8b206656f91fbcc4fde28c57a5b752561f1`); line identical: same
- Match: `.read(`
- Justification: _build_utils/__init__.py reads build config at build time.

```text
            with open(template, "r") as f:
                tmpl = f.read()

            tmpl_ = Tempita.sub(tmpl)
```

### 162. scikit-learn 1.5.2 · `capability-filesystem-write-executable`

- File:line: `sklearn/compose/_column_transformer.py:1523`
- Scanned dist: `scikit_learn-1.5.2-cp310-cp310-macosx_10_9_x86_64.whl` (`299406827fb9a4f862626d0fe6c122f5f87f8910b86fe5daa4c32dcd742139b6`)
- Installed wheel: `scikit_learn-1.5.2-cp311-cp311-manylinux_2_17_x86_64.manylinux2014_x86_64.whl` (`f8b0ccd4a902836493e026c03256e8b206656f91fbcc4fde28c57a5b752561f1`); line identical: same
- Match: `0755`
- Justification: compose/_column_transformer.py literal '0755' in an HTML repr color/string; not a chmod.

```text
    array([[ 0.90453403,  1.        ,  0.        ,  0.        ],
           [-1.50755672,  1.        ,  0.        ,  0.        ],
           [-0.30151134,  0.        ,  1.        ,  0.        ],
           [ ...
```

### 163. scikit-learn 1.5.2 · `capability-process-spawn`

- File:line: `sklearn/_build_utils/pre_build_helpers.py:47`
- Scanned dist: `scikit_learn-1.5.2-cp310-cp310-macosx_10_9_x86_64.whl` (`299406827fb9a4f862626d0fe6c122f5f87f8910b86fe5daa4c32dcd742139b6`)
- Installed wheel: `scikit_learn-1.5.2-cp311-cp311-manylinux_2_17_x86_64.manylinux2014_x86_64.whl` (`f8b0ccd4a902836493e026c03256e8b206656f91fbcc4fde28c57a5b752561f1`); line identical: same
- Match: `subprocess.check_output`
- Justification: _build_utils/pre_build_helpers.py check_output of the compiler at build time.

```text
                # will raise a CalledProcessError if return code was non-zero
                output = subprocess.check_output("./test_program")
                output = output.decode(sys.stdout.encoding or "utf-8").splitlines()
            else:
```

### 164. setuptools 84.1.0 · `capability-filesystem-delete`

- File:line: `setuptools/build_meta.py:416`
- Scanned dist: `setuptools-84.1.0-py3-none-any.whl` (`5231689c6ac8156cd155cfb98c3fd6fb252c3e7e9bd3d78b64d3c55f132624c9`)
- Installed wheel: `setuptools-84.1.0-py3-none-any.whl` (`5231689c6ac8156cd155cfb98c3fd6fb252c3e7e9bd3d78b64d3c55f132624c9`); line identical: same
- Match: `os.remove(`
- Justification: build_meta.py removes temp metadata during PEP 517 builds; build-only (absent from runtime image).

```text
                # os.rename will fail overwriting on non-Unix.
                os.remove(result_path)
            os.rename(os.path.join(tmp_dist_dir, result_basename), result_path)
```

### 165. setuptools 84.1.0 · `capability-filesystem-read`

- File:line: `setuptools/archive_util.py:180`
- Scanned dist: `setuptools-84.1.0-py3-none-any.whl` (`5231689c6ac8156cd155cfb98c3fd6fb252c3e7e9bd3d78b64d3c55f132624c9`)
- Installed wheel: `setuptools-84.1.0-py3-none-any.whl` (`5231689c6ac8156cd155cfb98c3fd6fb252c3e7e9bd3d78b64d3c55f132624c9`); line identical: same
- Match: `.read(`
- Justification: archive_util.py reads archive members when unpacking sdists.

```text
            ensure_directory(target)
            data = zipfile_obj.read(info.filename)
            with open(target, 'wb') as f:
                f.write(data)
```

### 166. setuptools 84.1.0 · `capability-filesystem-write-executable`

- File:line: `setuptools/_core_metadata.py:142`
- Scanned dist: `setuptools-84.1.0-py3-none-any.whl` (`5231689c6ac8156cd155cfb98c3fd6fb252c3e7e9bd3d78b64d3c55f132624c9`)
- Installed wheel: `setuptools-84.1.0-py3-none-any.whl` (`5231689c6ac8156cd155cfb98c3fd6fb252c3e7e9bd3d78b64d3c55f132624c9`); line identical: same
- Match: `os.chmod(`
- Justification: _core_metadata.py chmod of written metadata/scripts during install.

```text
        permissions = stat.S_IMODE(os.lstat(temp).st_mode)
        os.chmod(temp, permissions | stat.S_IRGRP | stat.S_IROTH)
        os.replace(temp, final)  # atomic operation.
    finally:
```

### 167. setuptools 84.1.0 · `capability-network-download`

- File:line: `setuptools/_vendor/jaraco/context/__init__.py:78`
- Scanned dist: `setuptools-84.1.0-py3-none-any.whl` (`5231689c6ac8156cd155cfb98c3fd6fb252c3e7e9bd3d78b64d3c55f132624c9`)
- Installed wheel: `setuptools-84.1.0-py3-none-any.whl` (`5231689c6ac8156cd155cfb98c3fd6fb252c3e7e9bd3d78b64d3c55f132624c9`); line identical: same
- Match: `urllib.request.urlopen(`
- Justification: _vendor/jaraco/context urlopen in a vendored helper for downloading archives on request.

```text
    try:
        req = urllib.request.urlopen(url)
        with tarfile.open(fileobj=req, mode='r|*') as tf:
            tf.extractall(path=target_dir, filter=_default_filter)
```

### 168. setuptools 84.1.0 · `capability-network-outbound`

- File:line: `setuptools/msvc.py:513`
- Scanned dist: `setuptools-84.1.0-py3-none-any.whl` (`5231689c6ac8156cd155cfb98c3fd6fb252c3e7e9bd3d78b64d3c55f132624c9`)
- Installed wheel: `setuptools-84.1.0-py3-none-any.whl` (`5231689c6ac8156cd155cfb98c3fd6fb252c3e7e9bd3d78b64d3c55f132624c9`); line identical: same
- Match: `.lookup(`
- Justification: msvc.py winreg/lookup name match for MSVC discovery (Windows only).

```text
        # Try to get path from registry, if fail use default path
        return self.ri.lookup(self.ri.vs, f'{self.vs_ver:0.1f}') or default

    @property
```

### 169. setuptools 84.1.0 · `capability-process-spawn`

- File:line: `setuptools/installer.py:121`
- Scanned dist: `setuptools-84.1.0-py3-none-any.whl` (`5231689c6ac8156cd155cfb98c3fd6fb252c3e7e9bd3d78b64d3c55f132624c9`)
- Installed wheel: `setuptools-84.1.0-py3-none-any.whl` (`5231689c6ac8156cd155cfb98c3fd6fb252c3e7e9bd3d78b64d3c55f132624c9`); line identical: same
- Match: `subprocess.check_call`
- Justification: installer.py check_call(pip) to fetch build dependencies; build-only.

```text
        try:
            subprocess.check_call(cmd)
        except subprocess.CalledProcessError as e:
            raise DistutilsError(str(e)) from e
```

### 170. six 1.17.0 · `capability-process-spawn`

- File:line: `six.py:740`
- Scanned dist: `six-1.17.0-py2.py3-none-any.whl` (`4721f391ed90541fddacab5acf947aa0d3dc7d27b2e1e8eda2be8970586c3274`)
- Installed wheel: `six-1.17.0-py2.py3-none-any.whl` (`4721f391ed90541fddacab5acf947aa0d3dc7d27b2e1e8eda2be8970586c3274`); line identical: same
- Match: `exec("`
- Justification: six.py exec() of a fixed reraise helper string for Python 2/3 compatibility.

```text
            _locs_ = _globs_
        exec("""exec _code_ in _globs_, _locs_""")

    exec_("""def reraise(tp, value, tb=None):
```

### 171. sqlalchemy 2.0.58 · `capability-filesystem-delete`

- File:line: `sqlalchemy/dialects/sqlite/provision.py:136`
- Scanned dist: `sqlalchemy-2.0.58-cp310-cp310-macosx_11_0_arm64.whl` (`d701a78738b23697270e892924a9a6b56575945ed92f98a46acc3df182ed3e67`)
- Installed wheel: `sqlalchemy-2.0.58-cp311-cp311-manylinux2014_x86_64.manylinux_2_17_x86_64.manylinux_2_28_x86_64.whl` (`3be707b48a7aa68f987ed82b219dff32de67677402a0c05356a631ec0ed86e4d`); line identical: same
- Match: `os.remove(`
- Justification: sqlalchemy/dialects/sqlite/provision.py:136 `os.remove(attach_path)` deletes a stale per-test attached SQLite database in SQLAlchemy's test provisioning (scanned macOS cp310 dist). Provisioning runs only under SQLAlchemy's pytest plugin.

```text
        if os.path.exists(attach_path):
            os.remove(attach_path)

        filename = engine.url.database
```

### 172. sqlalchemy 2.0.58 · `capability-filesystem-delete`

- File:line: `sqlalchemy/dialects/sqlite/provision.py:136`
- Scanned dist: `sqlalchemy-2.0.58-cp311-cp311-manylinux2014_x86_64.manylinux_2_17_x86_64.manylinux_2_28_x86_64.whl` (`3be707b48a7aa68f987ed82b219dff32de67677402a0c05356a631ec0ed86e4d`)
- Installed wheel: `sqlalchemy-2.0.58-cp311-cp311-manylinux2014_x86_64.manylinux_2_17_x86_64.manylinux_2_28_x86_64.whl` (`3be707b48a7aa68f987ed82b219dff32de67677402a0c05356a631ec0ed86e4d`); line identical: same
- Match: `os.remove(`
- Justification: Same `os.remove(attach_path)` line as row 171, reported from the installed Linux cp311 wheel; test provisioning only.

```text
        if os.path.exists(attach_path):
            os.remove(attach_path)

        filename = engine.url.database
```

### 173. sqlalchemy 2.0.58 · `capability-filesystem-read`

- File:line: `sqlalchemy/dialects/oracle/cx_oracle.py:888`
- Scanned dist: `sqlalchemy-2.0.58-cp310-cp310-macosx_11_0_arm64.whl` (`d701a78738b23697270e892924a9a6b56575945ed92f98a46acc3df182ed3e67`)
- Installed wheel: `sqlalchemy-2.0.58-cp311-cp311-manylinux2014_x86_64.manylinux_2_17_x86_64.manylinux_2_28_x86_64.whl` (`3be707b48a7aa68f987ed82b219dff32de67677402a0c05356a631ec0ed86e4d`); line identical: same
- Match: `.read(`
- Justification: sqlalchemy/dialects/oracle/cx_oracle.py:888 `outconverter=lambda value: value.read()` reads an Oracle LOB value returned by the database driver (scanned macOS cp310 dist); not a filesystem read. NIJA has no Oracle driver dependency.

```text
                                # the driver will await the read coroutine
                                outconverter=lambda value: value.read(),
                                arraysize=len_params,
                            )
```

### 174. sqlalchemy 2.0.58 · `capability-filesystem-read`

- File:line: `sqlalchemy/dialects/oracle/cx_oracle.py:888`
- Scanned dist: `sqlalchemy-2.0.58-cp311-cp311-manylinux2014_x86_64.manylinux_2_17_x86_64.manylinux_2_28_x86_64.whl` (`3be707b48a7aa68f987ed82b219dff32de67677402a0c05356a631ec0ed86e4d`)
- Installed wheel: `sqlalchemy-2.0.58-cp311-cp311-manylinux2014_x86_64.manylinux_2_17_x86_64.manylinux_2_28_x86_64.whl` (`3be707b48a7aa68f987ed82b219dff32de67677402a0c05356a631ec0ed86e4d`); line identical: same
- Match: `.read(`
- Justification: Same Oracle LOB `value.read()` line as row 173, reported from the installed Linux cp311 wheel.

```text
                                # the driver will await the read coroutine
                                outconverter=lambda value: value.read(),
                                arraysize=len_params,
                            )
```

### 175. sqlalchemy 2.0.58 · `capability-network-download`

- File:line: `sqlalchemy/dialects/oracle/base.py:421`
- Scanned dist: `sqlalchemy-2.0.58-cp310-cp310-macosx_11_0_arm64.whl` (`d701a78738b23697270e892924a9a6b56575945ed92f98a46acc3df182ed3e67`)
- Installed wheel: `sqlalchemy-2.0.58-cp311-cp311-manylinux2014_x86_64.manylinux_2_17_x86_64.manylinux_2_28_x86_64.whl` (`3be707b48a7aa68f987ed82b219dff32de67677402a0c05356a631ec0ed86e4d`); line identical: same
- Match: `fetch(`
- Justification: sqlalchemy/dialects/oracle/base.py:421 is reStructuredText module documentation ('Notes on LIMIT / OFFSET emulation (when fetch() method cannot be used)'); `fetch(` refers to SQL FETCH FIRST, not an HTTP download (scanned macOS cp310 dist).

```text
Notes on LIMIT / OFFSET emulation (when fetch() method cannot be used)
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
```

### 176. sqlalchemy 2.0.58 · `capability-network-download`

- File:line: `sqlalchemy/dialects/oracle/base.py:421`
- Scanned dist: `sqlalchemy-2.0.58-cp311-cp311-manylinux2014_x86_64.manylinux_2_17_x86_64.manylinux_2_28_x86_64.whl` (`3be707b48a7aa68f987ed82b219dff32de67677402a0c05356a631ec0ed86e4d`)
- Installed wheel: `sqlalchemy-2.0.58-cp311-cp311-manylinux2014_x86_64.manylinux_2_17_x86_64.manylinux_2_28_x86_64.whl` (`3be707b48a7aa68f987ed82b219dff32de67677402a0c05356a631ec0ed86e4d`); line identical: same
- Match: `fetch(`
- Justification: Same documentation line as row 175, reported under `capability-network-download` from the installed Linux cp311 wheel.

```text
Notes on LIMIT / OFFSET emulation (when fetch() method cannot be used)
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
```

### 177. sqlalchemy 2.0.58 · `capability-network-outbound`

- File:line: `sqlalchemy/dialects/oracle/base.py:421`
- Scanned dist: `sqlalchemy-2.0.58-cp310-cp310-macosx_11_0_arm64.whl` (`d701a78738b23697270e892924a9a6b56575945ed92f98a46acc3df182ed3e67`)
- Installed wheel: `sqlalchemy-2.0.58-cp311-cp311-manylinux2014_x86_64.manylinux_2_17_x86_64.manylinux_2_28_x86_64.whl` (`3be707b48a7aa68f987ed82b219dff32de67677402a0c05356a631ec0ed86e4d`); line identical: same
- Match: `fetch(`
- Justification: Same documentation line as row 175, reported under `capability-network-outbound` (scanned macOS cp310 dist); no socket or HTTP code on or near the line.

```text
Notes on LIMIT / OFFSET emulation (when fetch() method cannot be used)
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
```

### 178. sqlalchemy 2.0.58 · `capability-network-outbound`

- File:line: `sqlalchemy/dialects/oracle/base.py:421`
- Scanned dist: `sqlalchemy-2.0.58-cp311-cp311-manylinux2014_x86_64.manylinux_2_17_x86_64.manylinux_2_28_x86_64.whl` (`3be707b48a7aa68f987ed82b219dff32de67677402a0c05356a631ec0ed86e4d`)
- Installed wheel: `sqlalchemy-2.0.58-cp311-cp311-manylinux2014_x86_64.manylinux_2_17_x86_64.manylinux_2_28_x86_64.whl` (`3be707b48a7aa68f987ed82b219dff32de67677402a0c05356a631ec0ed86e4d`); line identical: same
- Match: `fetch(`
- Justification: Same documentation line as row 177, `capability-network-outbound`, from the installed Linux cp311 wheel.

```text
Notes on LIMIT / OFFSET emulation (when fetch() method cannot be used)
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
```

### 179. sqlalchemy 2.0.58 · `capability-process-spawn`

- File:line: `sqlalchemy/orm/_orm_constructors.py:1379`
- Scanned dist: `sqlalchemy-2.0.58-cp310-cp310-macosx_11_0_arm64.whl` (`d701a78738b23697270e892924a9a6b56575945ed92f98a46acc3df182ed3e67`)
- Installed wheel: `sqlalchemy-2.0.58-cp311-cp311-manylinux2014_x86_64.manylinux_2_17_x86_64.manylinux_2_28_x86_64.whl` (`3be707b48a7aa68f987ed82b219dff32de67677402a0c05356a631ec0ed86e4d`); line identical: same
- Match: `eval(`
- Justification: sqlalchemy/orm/_orm_constructors.py:1379 is the `relationship()` docstring warning that string arguments are evaluated with `eval()` (scanned macOS cp310 dist). No process is spawned; the eval applies to developer-written mapper strings, which NIJA's models supply as literals.

```text
      .. warning:: When passed as a Python-evaluable string, the
         argument is interpreted using Python's ``eval()`` function.
         **DO NOT PASS UNTRUSTED INPUT TO THIS STRING**.
         See :ref:`declarative_relationship_eval` f...
```

### 180. sqlalchemy 2.0.58 · `capability-process-spawn`

- File:line: `sqlalchemy/orm/_orm_constructors.py:1379`
- Scanned dist: `sqlalchemy-2.0.58-cp311-cp311-manylinux2014_x86_64.manylinux_2_17_x86_64.manylinux_2_28_x86_64.whl` (`3be707b48a7aa68f987ed82b219dff32de67677402a0c05356a631ec0ed86e4d`)
- Installed wheel: `sqlalchemy-2.0.58-cp311-cp311-manylinux2014_x86_64.manylinux_2_17_x86_64.manylinux_2_28_x86_64.whl` (`3be707b48a7aa68f987ed82b219dff32de67677402a0c05356a631ec0ed86e4d`); line identical: same
- Match: `eval(`
- Justification: Same `relationship()` docstring warning as row 179, reported from the installed Linux cp311 wheel.

```text
      .. warning:: When passed as a Python-evaluable string, the
         argument is interpreted using Python's ``eval()`` function.
         **DO NOT PASS UNTRUSTED INPUT TO THIS STRING**.
         See :ref:`declarative_relationship_eval` f...
```

### 181. starlette 1.3.1 · `capability-filesystem-read`

- File:line: `starlette/config.py:114`
- Scanned dist: `starlette-1.3.1-py3-none-any.whl` (`c7372aae11c3c3f26a42df7bd626cec2f47d03483d261d369516a615a53714c6`)
- Installed wheel: `starlette-1.3.1-py3-none-any.whl` (`c7372aae11c3c3f26a42df7bd626cec2f47d03483d261d369516a615a53714c6`); line identical: same
- Match: `.readlines(`
- Justification: config.py readlines() of the .env file the app configures.

```text
        with open(file_name, encoding=encoding) as input_file:
            for line in input_file.readlines():
                line = line.strip()
                if "=" in line and not line.startswith("#"):
```

### 182. stripe 7.11.0 · `capability-filesystem-read`

- File:line: `stripe/_api_requestor.py:439`
- Scanned dist: `stripe-7.11.0-py2.py3-none-any.whl` (`400a6c76497c19fa58ac295ba3d37f6e03bbefa7fd97bdbaa75a092f0e013d50`)
- Installed wheel: `stripe-7.11.0-py2.py3-none-any.whl` (`400a6c76497c19fa58ac295ba3d37f6e03bbefa7fd97bdbaa75a092f0e013d50`); line identical: same
- Match: `.read(`
- Justification: _api_requestor.py reads the response stream.

```text
            elif hasattr(stream, "read"):
                json_content = stream.read()
            else:
                raise NotImplementedError(
```

### 183. stripe 7.11.0 · `capability-network-download`

- File:line: `stripe/_http_client.py:521`
- Scanned dist: `stripe-7.11.0-py2.py3-none-any.whl` (`400a6c76497c19fa58ac295ba3d37f6e03bbefa7fd97bdbaa75a092f0e013d50`)
- Installed wheel: `stripe-7.11.0-py2.py3-none-any.whl` (`400a6c76497c19fa58ac295ba3d37f6e03bbefa7fd97bdbaa75a092f0e013d50`); line identical: same
- Match: `fetch(`
- Justification: _http_client.py fetch() for the async HTTP client (Stripe API).

```text
        try:
            result = self.urlfetch.fetch(
                url=url,
                method=method,
```

### 184. stripe 7.11.0 · `capability-network-outbound`

- File:line: `stripe/_http_client.py:521`
- Scanned dist: `stripe-7.11.0-py2.py3-none-any.whl` (`400a6c76497c19fa58ac295ba3d37f6e03bbefa7fd97bdbaa75a092f0e013d50`)
- Installed wheel: `stripe-7.11.0-py2.py3-none-any.whl` (`400a6c76497c19fa58ac295ba3d37f6e03bbefa7fd97bdbaa75a092f0e013d50`); line identical: same
- Match: `fetch(`
- Justification: _http_client.py same fetch(); the Stripe API is the library's purpose.

```text
        try:
            result = self.urlfetch.fetch(
                url=url,
                method=method,
```

### 185. stripe 7.11.0 · `capability-process-spawn`

- File:line: `stripe/_payment_method_configuration.py:913`
- Scanned dist: `stripe-7.11.0-py2.py3-none-any.whl` (`400a6c76497c19fa58ac295ba3d37f6e03bbefa7fd97bdbaa75a092f0e013d50`)
- Installed wheel: `stripe-7.11.0-py2.py3-none-any.whl` (`400a6c76497c19fa58ac295ba3d37f6e03bbefa7fd97bdbaa75a092f0e013d50`); line identical: same
- Match: `System (`
- Justification: _payment_method_configuration.py docstring 'BECS Direct Debit System (' text match; no process.

```text
        """
        Stripe users in Australia can accept Bulk Electronic Clearing System (BECS) direct debit payments from customers with an Australian bank account. Check
```

### 186. typing-extensions 4.15.0 · `capability-process-spawn`

- File:line: `typing_extensions.py:4116`
- Scanned dist: `typing_extensions-4.15.0-py3-none-any.whl` (`f0fa19c6845758ab08074a0cfa8b7aecb71c999ca73d62883bc25cc018c4e548`)
- Installed wheel: `typing_extensions-4.15.0-py3-none-any.whl` (`f0fa19c6845758ab08074a0cfa8b7aecb71c999ca73d62883bc25cc018c4e548`); line identical: same
- Match: `eval(c`
- Justification: typing_extensions.py eval() of string annotations in get_type_hints backports.

```text
            code = forward_ref.__forward_code__
            value = eval(code, globals, locals)
        forward_ref.__forward_evaluated__ = True
        forward_ref.__forward_value__ = value
```

### 187. urllib3 2.8.0 · `capability-filesystem-read`

- File:line: `urllib3/_request_methods.py:215`
- Scanned dist: `urllib3-2.8.0-py3-none-any.whl` (`0cf3cae568d36aa9576b28dfb35f11328f1cb974ca7647d9475ebb86c75ac6e3`)
- Installed wheel: `urllib3-2.8.0-py3-none-any.whl` (`0cf3cae568d36aa9576b28dfb35f11328f1cb974ca7647d9475ebb86c75ac6e3`); line identical: same
- Match: `.read(`
- Justification: _request_methods.py reads a request body stream.

```text
...          'fakefile': ('foofile.txt', 'contents of foofile'),
                'realfile': ('barfile.txt', open('realfile').read()),
                'typedfile': ('bazfile.bin', open('bazfile').read(),
                              'image/jpeg'),
```

### 188. urllib3 2.8.0 · `capability-network-download`

- File:line: `urllib3/contrib/emscripten/emscripten_fetch_worker.js:70`
- Scanned dist: `urllib3-2.8.0-py3-none-any.whl` (`0cf3cae568d36aa9576b28dfb35f11328f1cb974ca7647d9475ebb86c75ac6e3`)
- Installed wheel: `urllib3-2.8.0-py3-none-any.whl` (`0cf3cae568d36aa9576b28dfb35f11328f1cb974ca7647d9475ebb86c75ac6e3`); line identical: same
- Match: `fetch(`
- Justification: contrib/emscripten/emscripten_fetch_worker.js fetch() for the Pyodide/browser backend; unused on Linux.

```text
    try {
      const response = await fetch(event.data.url, event.data.fetchParams);
      // return the headers first via textencoder
      var headers = [];
```

### 189. urllib3 2.8.0 · `capability-network-outbound`

- File:line: `urllib3/filepost.py:11`
- Scanned dist: `urllib3-2.8.0-py3-none-any.whl` (`0cf3cae568d36aa9576b28dfb35f11328f1cb974ca7647d9475ebb86c75ac6e3`)
- Installed wheel: `urllib3-2.8.0-py3-none-any.whl` (`0cf3cae568d36aa9576b28dfb35f11328f1cb974ca7647d9475ebb86c75ac6e3`); line identical: same
- Match: `.lookup(`
- Justification: filepost.py mimetypes/codecs lookup() name match; no network.

```text
writer = codecs.lookup("utf-8")[3]

_TYPE_FIELDS_SEQUENCE = typing.Sequence[
```

### 190. uvicorn 0.27.1 · `capability-filesystem-delete`

- File:line: `uvicorn/main.py:589`
- Scanned dist: `uvicorn-0.27.1-py3-none-any.whl` (`5c89da2f3895767472a35556e539fd59f7edbe9b1e9c0e1c99eebeadc61838e4`)
- Installed wheel: `uvicorn-0.27.1-py3-none-any.whl` (`5c89da2f3895767472a35556e539fd59f7edbe9b1e9c0e1c99eebeadc61838e4`); line identical: same
- Match: `os.remove(`
- Justification: main.py removes the unix-domain socket file on shutdown.

```text
    if config.uds and os.path.exists(config.uds):
        os.remove(config.uds)  # pragma: py-win32

    if not server.started and not config.should_reload and config.workers == 1:
```

### 191. uvicorn 0.27.1 · `capability-filesystem-write-executable`

- File:line: `uvicorn/config.py:514`
- Scanned dist: `uvicorn-0.27.1-py3-none-any.whl` (`5c89da2f3895767472a35556e539fd59f7edbe9b1e9c0e1c99eebeadc61838e4`)
- Installed wheel: `uvicorn-0.27.1-py3-none-any.whl` (`5c89da2f3895767472a35556e539fd59f7edbe9b1e9c0e1c99eebeadc61838e4`); line identical: same
- Match: `os.chmod(`
- Justification: config.py chmod 0o666 on the unix socket so the proxy can connect.

```text
                uds_perms = 0o666
                os.chmod(self.uds, uds_perms)
            except OSError as exc:
                logger.error(exc)
```

### 192. uvicorn 0.27.1 · `capability-network-outbound`

- File:line: `uvicorn/config.py:510`
- Scanned dist: `uvicorn-0.27.1-py3-none-any.whl` (`5c89da2f3895767472a35556e539fd59f7edbe9b1e9c0e1c99eebeadc61838e4`)
- Installed wheel: `uvicorn-0.27.1-py3-none-any.whl` (`5c89da2f3895767472a35556e539fd59f7edbe9b1e9c0e1c99eebeadc61838e4`); line identical: same
- Match: `socket.socket(socket.AF_UNIX, socket.SOCK_STREAM`
- Justification: config.py creates the AF_UNIX listening socket.

```text
            path = self.uds
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            try:
                sock.bind(path)
```

### 193. uvicorn 0.27.1 · `capability-process-schedule`

- File:line: `uvicorn/protocols/http/h11_impl.py:80`
- Scanned dist: `uvicorn-0.27.1-py3-none-any.whl` (`5c89da2f3895767472a35556e539fd59f7edbe9b1e9c0e1c99eebeadc61838e4`)
- Installed wheel: `uvicorn-0.27.1-py3-none-any.whl` (`5c89da2f3895767472a35556e539fd59f7edbe9b1e9c0e1c99eebeadc61838e4`); line identical: same
- Match: `.Timer`
- Justification: protocols/http/h11_impl.py Timer name match on the keep-alive timeout handle.

```text
        # Timeouts
        self.timeout_keep_alive_task: asyncio.TimerHandle | None = None
        self.timeout_keep_alive = config.timeout_keep_alive
```

### 194. uvicorn 0.27.1 · `capability-process-spawn`

- File:line: `uvicorn/main.py:55`
- Scanned dist: `uvicorn-0.27.1-py3-none-any.whl` (`5c89da2f3895767472a35556e539fd59f7edbe9b1e9c0e1c99eebeadc61838e4`)
- Installed wheel: `uvicorn-0.27.1-py3-none-any.whl` (`5c89da2f3895767472a35556e539fd59f7edbe9b1e9c0e1c99eebeadc61838e4`); line identical: same
- Match: `system(`
- Justification: main.py platform.system() name match for OS detection.

```text
            platform.python_version(),
            platform.system(),
        )
    )
```

### 195. wcwidth 0.2.14 · `capability-process-schedule`

- File:line: `wcwidth/table_vs16.py:25`
- Scanned dist: `wcwidth-0.2.14-py2.py3-none-any.whl` (`a7bb560c8aee30f9957e5f9895805edd20602f2d7f720186dfd906e82b4982e1`)
- Installed wheel: `wcwidth-0.2.14-py2.py3-none-any.whl` (`a7bb560c8aee30f9957e5f9895805edd20602f2d7f720186dfd906e82b4982e1`); line identical: same
- Match: `.Timer`
- Justification: table_vs16.py timeit Timer name match in a generated table comment/benchmark.

```text
...0x023ef,),  # Black Right-pointing Dou..Black Right-pointing Tri
        (0x023f1, 0x023f2,),  # Stopwatch               ..Timer Clock
        (0x023f8, 0x023fa,),  # Double Vertical Bar     ..Black Circle For Record
        (0x024c2, 0x024c2,),  # C...
```

### 196. websocket-client 1.9.0 · `capability-filesystem-read`

- File:line: `websocket/_app.py:432`
- Scanned dist: `websocket_client-1.9.0-py3-none-any.whl` (`af248a825037ef591efbf6ed20cc5faa03d3b47b9e5a2230a529eeee1c1fc3ef`)
- Installed wheel: `websocket_client-1.9.0-py3-none-any.whl` (`af248a825037ef591efbf6ed20cc5faa03d3b47b9e5a2230a529eeee1c1fc3ef`); line identical: same
- Match: `.read(`
- Justification: _app.py reads from the socket in the app loop.

```text
                dispatcher.read(self.sock.sock, read, check)
            except (
                WebSocketConnectionClosedException,
```

### 197. websocket-client 1.9.0 · `capability-network-outbound`

- File:line: `websocket/_http.py:177`
- Scanned dist: `websocket_client-1.9.0-py3-none-any.whl` (`af248a825037ef591efbf6ed20cc5faa03d3b47b9e5a2230a529eeee1c1fc3ef`)
- Installed wheel: `websocket_client-1.9.0-py3-none-any.whl` (`af248a825037ef591efbf6ed20cc5faa03d3b47b9e5a2230a529eeee1c1fc3ef`); line identical: same
- Match: `socket.getaddrinfo(`
- Justification: _http.py getaddrinfo() to connect to the WebSocket URL.

```text
        if not phost:
            addrinfo_list = socket.getaddrinfo(
                hostname, port, 0, socket.SOCK_STREAM, socket.SOL_TCP
            )
```

### 198. websockets 13.1 · `capability-filesystem-read`

- File:line: `websockets/legacy/http.py:194`
- Scanned dist: `websockets-13.1-cp310-cp310-macosx_10_9_universal2.whl` (`f48c749857f8fb598fb890a75f540e3221d0976ed0bf879cf3c7eef34151acee`)
- Installed wheel: `websockets-13.1-cp311-cp311-manylinux_2_5_x86_64.manylinux1_x86_64.manylinux_2_17_x86_64.manylinux2014_x86_64.whl` (`87c6e35319b46b99e168eb98472d6c7d8634ee37750d7693656dc766395df096`); line identical: same
- Match: `.readline(`
- Justification: legacy/http.py readline() of the HTTP upgrade response.

```text
    # Security: this is bounded by the StreamReader's limit (default = 32 KiB).
    line = await stream.readline()
    # Security: this guarantees header values are small (hard-coded = 8 KiB)
    if len(line) > MAX_LINE_LENGTH:
```

### 199. websockets 13.1 · `capability-process-spawn`

- File:line: `websockets/version.py:54`
- Scanned dist: `websockets-13.1-cp310-cp310-macosx_10_9_universal2.whl` (`f48c749857f8fb598fb890a75f540e3221d0976ed0bf879cf3c7eef34151acee`)
- Installed wheel: `websockets-13.1-cp311-cp311-manylinux_2_5_x86_64.manylinux1_x86_64.manylinux_2_17_x86_64.manylinux2014_x86_64.whl` (`87c6e35319b46b99e168eb98472d6c7d8634ee37750d7693656dc766395df096`); line identical: same
- Match: `subprocess.run`
- Justification: version.py subprocess.run('git describe') only when run from a checkout.

```text
        try:
            description = subprocess.run(
                ["git", "describe", "--dirty", "--tags", "--long"],
                capture_output=True,
```

### 200. werkzeug 3.1.9 · `capability-filesystem-delete`

- File:line: `werkzeug/serving.py:750`
- Scanned dist: `werkzeug-3.1.9-py3-none-any.whl` (`6392e50c78460ba618e5b21f08a71f59c99ce99cdc6cf6e3dd7e6ccca8754fab`)
- Installed wheel: `werkzeug-3.1.9-py3-none-any.whl` (`6392e50c78460ba618e5b21f08a71f59c99ce99cdc6cf6e3dd7e6ccca8754fab`); line identical: same
- Match: `os.unlink(`
- Justification: serving.py unlinks a unix socket file for the dev server.

```text
            if os.path.exists(server_address):
                os.unlink(server_address)

        # Bind and activate will be handled manually, it should only
```

### 201. werkzeug 3.1.9 · `capability-filesystem-read`

- File:line: `werkzeug/formparser.py:294`
- Scanned dist: `werkzeug-3.1.9-py3-none-any.whl` (`6392e50c78460ba618e5b21f08a71f59c99ce99cdc6cf6e3dd7e6ccca8754fab`)
- Installed wheel: `werkzeug-3.1.9-py3-none-any.whl` (`6392e50c78460ba618e5b21f08a71f59c99ce99cdc6cf6e3dd7e6ccca8754fab`); line identical: same
- Match: `.read(`
- Justification: formparser.py reads the multipart request body.

```text
        items = parse_qsl(
            stream.read().decode(),
            keep_blank_values=True,
            errors="werkzeug.url_quote",
```

### 202. werkzeug 3.1.9 · `capability-network-download`

- File:line: `werkzeug/debug/console.py:70`
- Scanned dist: `werkzeug-3.1.9-py3-none-any.whl` (`6392e50c78460ba618e5b21f08a71f59c99ce99cdc6cf6e3dd7e6ccca8754fab`)
- Installed wheel: `werkzeug-3.1.9-py3-none-any.whl` (`6392e50c78460ba618e5b21f08a71f59c99ce99cdc6cf6e3dd7e6ccca8754fab`); line identical: same
- Match: `fetch(`
- Justification: debug/console.py fetch() in the debugger console JS; debugger disabled in production.

```text
    @staticmethod
    def fetch() -> str:
        try:
            stream = _stream.get()
```

### 203. werkzeug 3.1.9 · `capability-network-outbound`

- File:line: `werkzeug/_internal.py:162`
- Scanned dist: `werkzeug-3.1.9-py3-none-any.whl` (`6392e50c78460ba618e5b21f08a71f59c99ce99cdc6cf6e3dd7e6ccca8754fab`)
- Installed wheel: `werkzeug-3.1.9-py3-none-any.whl` (`6392e50c78460ba618e5b21f08a71f59c99ce99cdc6cf6e3dd7e6ccca8754fab`); line identical: same
- Match: `.lookup(`
- Justification: _internal.py lookup() name match; no network.

```text
        storage = self.lookup(instance)

        if self.name not in storage:
```

### 204. werkzeug 3.1.9 · `capability-process-spawn`

- File:line: `werkzeug/_reloader.py:275`
- Scanned dist: `werkzeug-3.1.9-py3-none-any.whl` (`6392e50c78460ba618e5b21f08a71f59c99ce99cdc6cf6e3dd7e6ccca8754fab`)
- Installed wheel: `werkzeug-3.1.9-py3-none-any.whl` (`6392e50c78460ba618e5b21f08a71f59c99ce99cdc6cf6e3dd7e6ccca8754fab`); line identical: same
- Match: `subprocess.call`
- Justification: _reloader.py subprocess.call restarting the dev-server reloader; dev only.

```text
            new_environ["WERKZEUG_RUN_MAIN"] = "true"
            exit_code = subprocess.call(args, env=new_environ, close_fds=False)

            if exit_code != 3:
```

### 205. xgboost 2.0.3 · `capability-filesystem-delete`

- File:line: `xgboost/testing/__init__.py:822`
- Scanned dist: `xgboost-2.0.3-py3-none-macosx_10_15_x86_64.macosx_11_0_x86_64.macosx_12_0_x86_64.whl` (`b21b2bb188b162c615fce468db93e3f995f3690e6184aadc7743b58466dc7f13`)
- Installed wheel: `xgboost-2.0.3-py3-none-manylinux2014_x86_64.whl` (`30bd5f789fad467fd49e04e5d19e04238b931682c3951a514da5c2410b3bf59c`); line identical: same
- Match: `os.remove(`
- Justification: testing/__init__.py os.remove() in test utilities.

```text
            for f in diff:
                os.remove(f)
```

### 206. xgboost 2.0.3 · `capability-filesystem-read`

- File:line: `xgboost/core.py:184`
- Scanned dist: `xgboost-2.0.3-py3-none-macosx_10_15_x86_64.macosx_11_0_x86_64.macosx_12_0_x86_64.whl` (`b21b2bb188b162c615fce468db93e3f995f3690e6184aadc7743b58466dc7f13`)
- Installed wheel: `xgboost-2.0.3-py3-none-manylinux2014_x86_64.whl` (`30bd5f789fad467fd49e04e5d19e04238b931682c3951a514da5c2410b3bf59c`); line identical: same
- Match: `.read(`
- Justification: core.py reads the libxgboost path/config.

```text
    with open(VERSION_FILE, encoding="ascii") as f:
        return f.read().strip()
```

### 207. xgboost 2.0.3 · `capability-network-outbound`

- File:line: `xgboost/tracker.py:61`
- Scanned dist: `xgboost-2.0.3-py3-none-macosx_10_15_x86_64.macosx_11_0_x86_64.macosx_12_0_x86_64.whl` (`b21b2bb188b162c615fce468db93e3f995f3690e6184aadc7743b58466dc7f13`)
- Installed wheel: `xgboost-2.0.3-py3-none-manylinux2014_x86_64.whl` (`30bd5f789fad467fd49e04e5d19e04238b931682c3951a514da5c2410b3bf59c`); line identical: same
- Match: `socket.getaddrinfo(`
- Justification: tracker.py getaddrinfo() for the distributed-training Rabit tracker; not used by NIJA.

```text
    """Get ip from host"""
    return socket.getaddrinfo(host, None)[0][4][0]
```

### 208. xgboost 2.0.3 · `capability-process-spawn`

- File:line: `xgboost/callback.py:230`
- Scanned dist: `xgboost-2.0.3-py3-none-macosx_10_15_x86_64.macosx_11_0_x86_64.macosx_12_0_x86_64.whl` (`b21b2bb188b162c615fce468db93e3f995f3690e6184aadc7743b58466dc7f13`)
- Installed wheel: `xgboost-2.0.3-py3-none-manylinux2014_x86_64.whl` (`30bd5f789fad467fd49e04e5d19e04238b931682c3951a514da5c2410b3bf59c`); line identical: same
- Match: `eval(e`
- Justification: callback.py eval() of a metric-name string in the evaluation callback.

```text
        if self.is_cv:
            scores = model.eval(epoch, self.metric, self._output_margin)
            scores = _aggcv(scores)
            self.aggregated_cv = scores
```
