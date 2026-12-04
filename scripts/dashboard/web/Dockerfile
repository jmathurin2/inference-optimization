# HDDB dashboard static server — pinned node, no latest tags.
FROM node:22.11.0-slim

WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci --omit=dev && npm cache clean --force
COPY serve-static.js ./

ENV NODE_ENV=production
EXPOSE 8080
CMD ["node", "serve-static.js"]