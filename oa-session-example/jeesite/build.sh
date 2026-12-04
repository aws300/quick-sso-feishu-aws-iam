#!/bin/bash
# Builds ghcr.io/aws300/deploy:oa-jeesite-4.1.8: JeeSite v4.1.8 (github.com/thinkgem/jeesite5,
# tag v4.1.8) with its data as InitData leaves it, for amd64 and arm64.
#
#   BUILD_HOST=user@host ./build.sh     a Docker host with buildx (amd64 and arm64)
#
# On the build host, in containers only: Maven 3.6 + JDK 8 compiles the source, runs JeeSite's
# InitData against a throw-away MariaDB 10.6, packages the war, and the dump goes into the
# image (/init/10-jeesite.sql.gz, read by the database's first start, kubernetes.yaml). The
# file manager module is left out: it is not open source, maven.jeesite.net answers 401 for it.
# The image is pushed with crane (CRANE, default: crane on the PATH) from here.
set -euo pipefail
cd "$(dirname "$0")"
: "${BUILD_HOST:?set BUILD_HOST to a Docker host with buildx}"
CRANE=${CRANE:-crane}
IMAGE=${IMAGE:-ghcr.io/aws300/deploy:oa-jeesite-4.1.8}
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
git clone -q --depth 1 --branch v4.1.8 https://github.com/thinkgem/jeesite5.git "$work/repo"
git -C "$work/repo" archive --format=tar HEAD > "$work/src.tar"
ssh "$BUILD_HOST" 'rm -rf ~/jeesite-build && mkdir -p ~/jeesite-build/image'
scp -q "$work/src.tar" InitData.java "$BUILD_HOST:jeesite-build/"
scp -q Dockerfile "$BUILD_HOST:jeesite-build/image/"
ssh "$BUILD_HOST" bash -s <<'REMOTE'
set -euo pipefail
cd ~/jeesite-build
mkdir src && tar -xf src.tar -C src
perl -0pi -e 's{\s*<!-- 文件管理 -->\s*<dependency>\s*<groupId>com.jeesite</groupId>\s*<artifactId>jeesite-module-filemanager</artifactId>.*?</dependency>}{}s' src/web/pom.xml
cp InitData.java src/web/src/test/java/com/jeesite/test/InitData.java
! grep -n filemanager src/web/pom.xml src/web/src/test/java/com/jeesite/test/InitData.java
docker rm -f jsb-db >/dev/null 2>&1 || true
docker network create jsb >/dev/null 2>&1 || true
docker run -d --name jsb-db --network jsb -e MARIADB_ROOT_PASSWORD=build-only -e MARIADB_DATABASE=jeesite \
  mariadb:10.6 --character-set-server=utf8mb4 --collation-server=utf8mb4_general_ci >/dev/null
MVN="docker run --rm --network jsb -v $PWD/src:/src -v jsb-m2:/root/.m2 maven:3.6.3-jdk-8"
$MVN bash -c 'cd /src/root && mvn -B -q install -Dmaven.test.skip=true'
for i in $(seq 60); do docker exec jsb-db mariadb -uroot -pbuild-only -e 'select 1' jeesite >/dev/null 2>&1 && break; sleep 2; done
URL='jdbc:mysql://jsb-db:3306/jeesite?useSSL=false&useUnicode=true&characterEncoding=utf-8&zeroDateTimeBehavior=convertToNull'
$MVN bash -c "cd /src/web && mvn -B test -Dmaven.test.skip=false -Dtest=com.jeesite.test.InitData -Djeesite.initdata=true -Djdbc.jta.enabled=false -DfailIfNoTests=false -Djdbc.url='$URL' -Djdbc.username=root -Djdbc.password=build-only" > init.log 2>&1 || { tail -60 init.log; exit 1; }
$MVN bash -c 'cd /src/web && mvn -B -q package -Dmaven.test.skip=true'
docker exec jsb-db mariadb-dump -uroot -pbuild-only --single-transaction --routines --databases jeesite > jeesite.sql
docker rm -f jsb-db >/dev/null
mkdir -p image/app image/init
(cd image/app && unzip -q ../../src/web/target/web.war)
gzip -9c jeesite.sql > image/init/10-jeesite.sql.gz
docker run --rm -v "$PWD":/w alpine rm -rf /w/src   # written as root by the containers
cd image && docker buildx build --platform linux/amd64,linux/arm64 --output type=oci,dest=../image.tar . | tail -2
REMOTE
mkdir "$work/oci"
ssh "$BUILD_HOST" 'cat ~/jeesite-build/image.tar' | tar -xf - -C "$work/oci"
"$CRANE" push "$work/oci" "$IMAGE"
