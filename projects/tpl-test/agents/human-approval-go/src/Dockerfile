FROM golang:1.26 AS build
WORKDIR /src
COPY go.mod go.sum ./
RUN go mod download
COPY . .
RUN CGO_ENABLED=0 go build -trimpath -ldflags="-s -w" -o /agent .

# The final image holds only the program and the certificates it needs. There is no shell in it.
FROM gcr.io/distroless/static-debian12
COPY --from=build /agent /agent
# $HOME keeps the conversations. Foundry saves it for each session.
ENV HOME=/root
EXPOSE 8088
ENTRYPOINT ["/agent"]
