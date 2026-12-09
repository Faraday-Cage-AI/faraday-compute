# Pinned upstream connector. The tunnel credential is supplied at runtime.
FROM cloudflare/cloudflared:2026.12.0@sha256:cfe98613e211b393c5dd7dfd7adc4d302a16d87d7601b5f193edf343cc1e0254
USER 65532:65532
ENTRYPOINT ["cloudflared"]
CMD ["tunnel", "--no-autoupdate", "--metrics", "0.0.0.0:2000", "--protocol", "http2", "--edge-ip-version", "4", "run"]
