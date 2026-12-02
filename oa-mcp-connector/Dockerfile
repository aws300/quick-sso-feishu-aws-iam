# Build: docker build -t oa-mcp-connector .
# Run:   docker run -p 8080:8080 --env-file .env -v $PWD/configs:/app/configs:ro oa-mcp-connector
FROM golang:1.27-alpine AS build
WORKDIR /src
COPY go.mod go.sum ./
RUN go mod download
COPY . .
RUN CGO_ENABLED=0 go build -trimpath -ldflags '-s -w' -o /out/server ./cmd/server

FROM alpine:3.22
RUN apk add --no-cache ca-certificates tzdata && adduser -D -H -u 10001 app
WORKDIR /app
COPY --from=build /out/server /app/server
COPY configs/config.yaml /app/configs/config.yaml
USER 10001
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=3s CMD wget -qO- http://127.0.0.1:8080/healthz || exit 1
ENTRYPOINT ["/app/server"]
CMD ["-c", "/app/configs/config.yaml"]
