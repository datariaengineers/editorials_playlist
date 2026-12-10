# Values the deployed stack was applied with. Committed so a plain
# `terraform apply` from the repo matches production. Not secret: this is the
# secret's ARN, not its contents.
secrets_manager_arn = "arn:aws:secretsmanager:eu-west-1:685175429580:secret:editorials-playlist-secrets-G5YH6B"
