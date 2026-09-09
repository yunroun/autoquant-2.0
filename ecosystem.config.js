module.exports = {
  apps: [
    {
      name: 'bot-scheduler',
      script: './venv/bin/python',
      args: 'bots/run_scheduler.py',
      cwd: './',
      autorestart: true,
      watch: false,
      max_memory_restart: '1G',
      log_date_format: 'YYYY-MM-DD HH:mm:ss'
    },
    {
      name: 'bot-monitor',
      script: './venv/bin/python',
      args: 'bots/bot_monitor.py',
      cwd: './',
      autorestart: true,
      watch: false,
      max_memory_restart: '200M',
      log_date_format: 'YYYY-MM-DD HH:mm:ss'
    },
    {
      name: 'health-checker',
      script: './venv/bin/python',
      args: 'bots/health_checker.py',
      cwd: './',
      autorestart: true,
      watch: false,
      max_memory_restart: '300M',
      log_date_format: 'YYYY-MM-DD HH:mm:ss'
    }
  ]
};
