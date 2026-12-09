FROM rust@sha256:114c7a4425406451c2866b6aafe69fe29b1b298832db1277d411ac73c82d04d6
ARG TARGETARCH
ENV RADHOUSE_NATIVE_PAGE_ONLY=1 CARGO_TARGET_DIR=/build-target
WORKDIR /build
COPY source /build
RUN --mount=type=cache,id=cargo-registry,target=/usr/local/cargo/registry --mount=type=cache,id=cargo-git,target=/usr/local/cargo/git --mount=type=cache,id=cargo-target-${TARGETARCH},target=/build-target \
    ARCH="${TARGETARCH:-$(dpkg --print-architecture)}" && \
    case "${ARCH}" in \
      amd64) RUST_TARGET="x86_64-unknown-linux-gnu" ;; \
      arm64) RUST_TARGET="aarch64-unknown-linux-gnu" ;; \
      *) echo "Unsupported TARGETARCH: ${ARCH}" >&2; exit 1 ;; \
    esac && \
    cargo test --locked --profile ci --jobs 2 --target "${RUST_TARGET}" --manifest-path cli/Cargo.toml radhouse_ -- --test-threads=1 && \
    cargo test --locked --profile ci --jobs 2 --target "${RUST_TARGET}" --manifest-path cli/Cargo.toml native::stream -- --test-threads=1 && \
    cargo test --locked --profile ci --jobs 2 --target "${RUST_TARGET}" --manifest-path cli/Cargo.toml native::browser::tests -- --test-threads=1 && \
    cargo test --locked --profile ci --jobs 2 --target "${RUST_TARGET}" --manifest-path cli/Cargo.toml flags::tests -- --test-threads=1 && \
    cargo build --locked --profile ci --jobs 2 --target "${RUST_TARGET}" --manifest-path cli/Cargo.toml && \
    cp "/build-target/${RUST_TARGET}/ci/agent-browser" /opt/page-only-agent-browser
