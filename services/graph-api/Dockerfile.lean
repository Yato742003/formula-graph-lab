FROM cgr.dev/chainguard/wolfi-base@sha256:f451ed0bb366a673c00f8c785c525714aee443096c7e2376b7b98aa0b74c88d7 AS lean-builder

ARG TARGETARCH=amd64
ARG LEAN_VERSION=v4.36.0
ARG MATHLIB_COMMIT=fc4f59e577feb1a4956671bc04ac18aaaf8cd842

RUN apk add --no-cache \
    openssl-4.0-libcrypto=4.0.4-r0 openssl-4.0-libssl=4.0.4-r0 \
    ca-certificates coreutils curl git gmp libgcc libstdc++ gnutar gzip zstd findutils

RUN set -eu; \
    case "${TARGETARCH}" in \
      amd64) \
        LEAN_ASSET="lean-4.36.0-linux.tar.zst"; \
        LEAN_SHA256="2b7ab1ed8b92d2e6abfaf41344823b510064dbc9c0260cac73eb496ab2dea6eb" ;; \
      arm64) \
        LEAN_ASSET="lean-4.36.0-linux_aarch64.tar.zst"; \
        LEAN_SHA256="35471998152191ef809418ce5bf61f8fc5f209e5e3be05b48bdc4949fdb3e726" ;; \
      *) echo "Unsupported TARGETARCH: ${TARGETARCH}" >&2; exit 1 ;; \
    esac; \
    curl -fsSL "https://github.com/leanprover/lean4/releases/download/${LEAN_VERSION}/${LEAN_ASSET}" -o /tmp/lean.tar.zst; \
    echo "${LEAN_SHA256}  /tmp/lean.tar.zst" | sha256sum -c -; \
    mkdir -p /opt/lean/toolchain; \
    zstd -dc /tmp/lean.tar.zst | tar -xf - --strip-components=1 -C /opt/lean/toolchain; \
    rm -f /tmp/lean.tar.zst

ENV PATH="/opt/lean/toolchain/bin:/usr/local/bin:/usr/bin:/bin"

WORKDIR /tmp/mathlib4
RUN set -eu; \
    git init -q; \
    git remote add origin https://github.com/leanprover-community/mathlib4.git; \
    git fetch --depth 1 origin "${MATHLIB_COMMIT}"; \
    git checkout -q FETCH_HEAD; \
    test "$(git rev-parse HEAD)" = "${MATHLIB_COMMIT}"; \
    test "$(tr -d '[:space:]' < lean-toolchain)" = "leanprover/lean4:${LEAN_VERSION}"; \
    lake exe cache get \
      Mathlib.Tactic.Ring \
      Mathlib.Tactic.FieldSimp \
      Mathlib.Tactic.Linarith \
      Mathlib.Tactic.NormNum \
      Mathlib.Tactic.Positivity \
      Mathlib.Tactic.Lift \
      Mathlib.Data.Int.Basic \
      Mathlib.Data.Complex.Basic \
      Mathlib.Data.Real.Basic \
      Mathlib.Data.Real.Sqrt \
      Mathlib.Analysis.SpecialFunctions.Trigonometric.Basic \
      Mathlib.Analysis.SpecialFunctions.Pow.Real \
      Mathlib.Analysis.SpecialFunctions.Log.Basic \
      Mathlib.Analysis.SpecialFunctions.ExpDeriv \
      Mathlib.Algebra.Order.Ring.Pow; \
    mkdir -p /opt/lean/lib; \
    OLD_IFS="${IFS}"; \
    IFS=':'; \
    for path_dir in $(lake env printenv LEAN_PATH); do \
      case "${path_dir}" in \
        ""|/opt/lean/toolchain/*) continue ;; \
      esac; \
      if [ -d "${path_dir}" ]; then \
        cp -a "${path_dir}/." /opt/lean/lib/; \
      fi; \
    done; \
    IFS="${OLD_IFS}"; \
    find /opt/lean/lib -type f \( -name '*.ilean' -o -name '*.hash' -o -name '*.trace' \
      -o -name '*.lock' -o -name '*.log' -o -name '*.c' -o -name '*.o' -o -name '*.a' \) -delete; \
    rm -rf /tmp/mathlib4 /root/.cache; \
    mkdir -p /opt/lean/toolchain-slim/bin /opt/lean/toolchain-slim/lib; \
    cp -a /opt/lean/toolchain/bin/lean /opt/lean/toolchain-slim/bin/lean; \
    cp -a /opt/lean/toolchain/lib/lean /opt/lean/toolchain-slim/lib/lean; \
    find /opt/lean/toolchain/lib -maxdepth 1 \( -name '*.so' -o -name '*.so.*' \) -exec cp -a {} /opt/lean/toolchain-slim/lib/ \;; \
    find /opt/lean/toolchain-slim/lib/lean -name '*.a' -delete; \
    rm -rf /opt/lean/toolchain && mv /opt/lean/toolchain-slim /opt/lean/toolchain; \
    chmod -R a+rX,go-w /opt/lean/lib /opt/lean/toolchain

FROM cgr.dev/chainguard/wolfi-base@sha256:f451ed0bb366a673c00f8c785c525714aee443096c7e2376b7b98aa0b74c88d7
# Refresh OpenSSL inherited from the pinned base; apk add alone retains vulnerable base packages.
RUN apk add --no-cache \
    openssl-4.0-libcrypto=4.0.4-r0 openssl-4.0-libssl=4.0.4-r0 \
    coreutils gmp libgcc libstdc++

COPY --from=lean-builder /opt/lean/toolchain /opt/lean/toolchain
COPY --from=lean-builder /opt/lean/lib /opt/lean/lib

ENV PATH="/opt/lean/toolchain/bin:/usr/local/bin:/usr/bin:/bin" \
    LEAN_PATH="/opt/lean/lib:/opt/lean/toolchain/lib/lean" \
    HOME="/nonexistent"

USER 65534:65534

RUN printf 'import Mathlib.Data.Real.Basic\nimport Mathlib.Tactic.Ring\ntheorem fgl_smoke (a b : ℝ) : (a + b) ^ 2 = a ^ 2 + 2 * a * b + b ^ 2 := by ring\n#print axioms fgl_smoke\n' | lean --stdin
