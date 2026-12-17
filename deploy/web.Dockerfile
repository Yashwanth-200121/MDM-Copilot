# MDM Copilot web: the Node runtime, which also serves the built React frontend from the same address.
# Build from the repo root:
#   docker build -f deploy/web.Dockerfile -t mdm-web .
FROM node:20-slim AS frontend
WORKDIR /src
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
# "/" = call the runtime on the same address the page came from
ENV VITE_RUNTIME_BASE=/
RUN npm run build

FROM node:20-slim
ENV NODE_ENV=production PORT=4200 STATIC_DIR=/srv/public
WORKDIR /srv
COPY runtime/package.json runtime/package-lock.json ./
RUN npm ci --omit=dev
COPY runtime/server.mjs runtime/history-runner.mjs ./
COPY --from=frontend /src/dist /srv/public
EXPOSE 4200
USER node
CMD ["node", "server.mjs"]
