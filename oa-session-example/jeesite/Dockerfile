# JeeSite v4.1.8 (github.com/thinkgem/jeesite5, tag v4.1.8) without the file manager
# module, built by oa-session-example/jeesite/build.sh. /init holds the database as
# InitData left it, for the database's first start.
FROM eclipse-temurin:8-jre
ENV TZ=Asia/Shanghai LANG=C.UTF-8 JAVA_OPTS="-Xms256m -Xmx768m -XX:MaxMetaspaceSize=384m"
COPY app /app
COPY init /init
WORKDIR /app/WEB-INF
# JeeSite's own configuration, unchanged; only the database comes from the environment (what
# the upstream image takes from application-prod.yml). The context path stays /js.
ENTRYPOINT ["sh", "-c", "exec java -cp /app $JAVA_OPTS -Djdbc.url=\"$DB_URL\" -Djdbc.username=\"$DB_USER\" -Djdbc.password=\"$DB_PASSWORD\" org.springframework.boot.loader.WarLauncher"]
EXPOSE 8980
