import org.flywaydb.core.Flyway;

/**
 * 데모 DB 에 서비스와 같은 Flyway 마이그레이션을 적용한다. 서비스 bootJar 안의 Flyway 라이브러리를 그대로 써서(run.sh),
 * flyway_schema_history 의 체크섬이 서비스 기동 때의 validate 와 일치한다.
 *
 * <pre>DEMO_PG_PASSWORD=... java -cp 'lib/*' Migrate.java jdbc:postgresql://127.0.0.1:55432/live demo &lt;migration 폴더&gt;</pre>
 */
public class Migrate {
    public static void main(String[] args) {
        var result =
                Flyway.configure()
                        .dataSource(args[0], args[1], System.getenv("DEMO_PG_PASSWORD"))
                        .locations("filesystem:" + args[2])
                        .load()
                        .migrate();
        System.out.println(
                "  " + result.database + ": 마이그레이션 " + result.migrationsExecuted + "개 적용 (Flyway, 버전 " + result.targetSchemaVersion + ")");
    }
}
