FROM node:22-alpine

WORKDIR /app
COPY server.js ./
ENV NODE_ENV=production
USER node
EXPOSE 8080

HEALTHCHECK --interval=5s --timeout=2s --retries=12 \
  CMD node -e "fetch('http://127.0.0.1:8080/health').then(r=>process.exit(r.ok?0:1)).catch(()=>process.exit(1))"

CMD ["node", "server.js"]
