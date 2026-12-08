// Routes JMeter plugin loggers into dedicated files under plugin-logs/ so they
// can be collected as a HyperExecute artifact. Invoked from the Test Plan's
// User Defined Variables via ${__groovy(evaluate(new File('plugin_logging.groovy')))},
// which runs before Backend Listeners start, so their startup logs are captured.
import org.apache.logging.log4j.Level
import org.apache.logging.log4j.LogManager
import org.apache.logging.log4j.core.LoggerContext
import org.apache.logging.log4j.core.appender.FileAppender
import org.apache.logging.log4j.core.config.LoggerConfig
import org.apache.logging.log4j.core.layout.PatternLayout

def targets = [
    'org.datadog'                          : 'plugin-logs/datadog-backend-listener.log',
    'com.dynatrace'                        : 'plugin-logs/dynatrace-mint-listener.log',
    'org.apache.jmeter.visualizers.backend': 'plugin-logs/jmeter-backend-listener.log',
]

def ctx = (LoggerContext) LogManager.getContext(false)
def cfg = ctx.getConfiguration()
if (cfg.getAppenders().containsKey('plugin-logs:org.datadog')) {
    return 'already-configured'
}
def layout = PatternLayout.newBuilder()
        .withPattern('%d{yyyy-MM-dd HH:mm:ss,SSS} %-5p [%t] %c: %m%n')
        .withConfiguration(cfg)
        .build()

targets.each { pkg, file ->
    def appender = FileAppender.newBuilder()
            .withFileName(file)
            .withAppend(false)
            .withImmediateFlush(true)
            .setName("plugin-logs:${pkg}")
            .setLayout(layout)
            .setConfiguration(cfg)
            .build()
    appender.start()
    cfg.addAppender(appender)

    // additive=true keeps the lines in jmeter.log as well
    def loggerCfg = new LoggerConfig(pkg, Level.DEBUG, true)
    loggerCfg.addAppender(appender, Level.DEBUG, null)
    cfg.addLogger(pkg, loggerCfg)
}
ctx.updateLoggers()
return 'configured'
