# Build: docker build -t oa-mcp-connector .
# Run (OAuth mode):   docker run -p 8080:8080 --env-file .env oa-mcp-connector
# Run (browser mode): docker run -p 8080:8080 -p 8081:8081 --env-file .env \
#                       -e CONFIG_PATH=/app/configs/config.browser.yaml oa-mcp-connector
FROM golang:1.27-alpine AS build
WORKDIR /src
COPY go.mod go.sum ./
RUN go mod download
COPY . .
RUN CGO_ENABLED=0 go build -trimpath -ldflags '-s -w' -o /out/server ./cmd/server

FROM alpine:3.22
# chromium and the CJK font are for the browser mode (headless Chrome per operation). tini is
# PID 1: it reaps the helper processes Chrome leaves behind when it exits.
RUN apk add --no-cache ca-certificates tzdata tini chromium font-noto-cjk && adduser -D -u 10001 app
WORKDIR /app
COPY --from=build /out/server /app/server
COPY configs/ /app/configs/
USER 10001
# 8080: OAuth, MCP, REST at /_/connector/<product>/ (direct, or behind a proxy route that removes its prefix).
# 8081: sign-in page behind /_/mcp/ of the application hosts (browser mode).
EXPOSE 8080 8081
HEALTHCHECK --interval=30s --timeout=3s CMD wget -qO- http://127.0.0.1:8080/healthz || exit 1
ENTRYPOINT ["/sbin/tini", "--", "/app/server"]
CMD []
