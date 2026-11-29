FROM nginx:1.28-alpine-slim

RUN rm -rf /usr/share/nginx/html/* /etc/nginx/conf.d/*

COPY --chmod=644 nginx.conf /etc/nginx/nginx.conf
COPY --chown=nginx:nginx index.html styles.css file-library.css file-library.js app.js attachments.js chats.js data.js document.js services.js workspace.js /usr/share/nginx/html/
COPY --chown=nginx:nginx assets/ /usr/share/nginx/html/assets/

USER nginx
EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=3s --start-period=5s --retries=3 \
  CMD wget -qO- http://127.0.0.1:8080/healthz >/dev/null || exit 1

ENTRYPOINT ["nginx", "-g", "daemon off;"]
