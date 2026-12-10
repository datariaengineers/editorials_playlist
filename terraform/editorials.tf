# Editorials snapshot runs: one `uv run main.py` invocation each.
#
# All times are Italian local time (Europe/Rome, DST-aware): "00:00" is the
# real Italian midnight all year, not 00:00 UTC.
#
# - hourly : every hour on the hour, every day (midnights included);
# - friday : 00:05 to 00:55 every 5 minutes on Friday AND on Saturday, i.e.
#            the hour after the Thursday->Friday midnight and the hour after
#            the Friday->Saturday one, to see when the New Music Friday
#            refresh lands. Only these two hours: more frequent runs would
#            hammer Spotify's embed endpoint.
#
# The two never fire at the same minute (the 5-minute one starts at :05). A run
# lasts ~2 minutes; if one ever overlaps the next, the second exits at once
# (Postgres advisory lock in src/processor.py).

locals {
  editorials_schedules = {
    hourly = {
      name        = "daily-editorials-playlist-snapshot"
      description = "Editorial-playlist snapshot every hour (Europe/Rome)"
      expression  = "cron(0 * * * ? *)"
    }
    friday = {
      name        = "friday-editorials-playlist-snapshot"
      description = "Editorial-playlist snapshot every 5 minutes, Friday and Saturday 00:05-00:55 (Europe/Rome)"
      expression  = "cron(5/5 0 ? * FRI,SAT *)"
    }
  }
}

# The former single daily schedule is the "hourly" one now: keep it in place.
moved {
  from = aws_scheduler_schedule.daily_editorials_pipeline
  to   = aws_scheduler_schedule.editorials_pipeline["hourly"]
}

resource "aws_scheduler_schedule" "editorials_pipeline" {
  for_each = local.editorials_schedules

  name                         = each.value.name
  description                  = each.value.description
  group_name                   = aws_scheduler_schedule_group.ep_jobs.name
  schedule_expression          = each.value.expression
  schedule_expression_timezone = var.timezone
  # Set to "DISABLED" to pause.
  state = "ENABLED"

  flexible_time_window {
    mode = "OFF"
  }

  target {
    arn      = aws_ecs_cluster.ep.arn
    role_arn = aws_iam_role.eventbridge_scheduler_role.arn

    ecs_parameters {
      task_definition_arn = aws_ecs_task_definition.ep.arn
      launch_type         = "FARGATE"
      propagate_tags      = "TASK_DEFINITION"

      network_configuration {
        subnets          = data.aws_subnets.public.ids
        security_groups  = [aws_security_group.ecs_tasks.id]
        assign_public_ip = true
      }
    }

    input = jsonencode({
      containerOverrides = [
        {
          name    = var.container_name
          command = ["uv", "run", "main.py"]
        }
      ]
    })

    # Retries cover a failed RunTask call, not a failed run. Keep them inside
    # the gap to the next run so a late retry never doubles up with it.
    retry_policy {
      maximum_retry_attempts       = 2
      maximum_event_age_in_seconds = 240
    }
  }
}

output "editorials_pipeline_schedule_arns" {
  description = "ARNs of the editorials schedules, by key"
  value       = { for k, s in aws_scheduler_schedule.editorials_pipeline : k => s.arn }
}

output "editorials_pipeline_cadence" {
  description = "When the editorials schedules fire"
  value       = "Hourly, plus every 5 minutes Friday and Saturday 00:05-00:55 (${var.timezone})"
}
