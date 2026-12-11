# web: 빌드는 컨테이너 안에서(node), 결과물은 nginx가 같은 출처로 제공하고 /api는 api로 넘긴다.
FROM node:22-alpine AS build
WORKDIR /w
COPY package.json ./
RUN npm install --no-audit --no-fund
COPY . .
RUN npm run build
FROM nginx:1.27-alpine
COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /w/dist /usr/share/nginx/html
