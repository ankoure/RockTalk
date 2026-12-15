# Read-only AWS logins for people outside the project: the S3 side of
# deploy/reader_role.sql (docs/deploy.md, "Read-only AWS users").
#
# Each name in var.reader_users gets an IAM user of their own,
# rocktalk-reader-<name>, with no console password. They list and read the
# whole data bucket. That includes reports/ (users' report results), batch/
# (job state and logs) and nlp/ (labelling work), so only add people who may
# see those. They can't write anything, or touch any other bucket or service
# in the account, which other projects share.
#
# Access keys aren't made here, so the secret stays out of the state file:
#
#   aws iam create-access-key --profile admin --user-name rocktalk-reader-<name>
#
# Removing a name from the list deletes the user. Delete their access keys
# first (aws iam delete-access-key), or the apply fails.

variable "reader_users" {
  description = "People who get a read-only IAM user for the data bucket, as short names, e.g. [\"daven-quinn\"]. The user is rocktalk-reader-<short name>."
  type        = list(string)
  default     = []
}

data "aws_iam_policy_document" "reader" {
  statement {
    sid       = "ReadTheDataBucket"
    actions   = ["s3:GetObject"]
    resources = ["arn:aws:s3:::${var.data_bucket}/*"]
  }
  statement {
    sid       = "ListTheDataBucket"
    actions   = ["s3:ListBucket", "s3:GetBucketLocation"]
    resources = ["arn:aws:s3:::${var.data_bucket}"]
  }
}

resource "aws_iam_policy" "reader" {
  count       = length(var.reader_users) > 0 ? 1 : 0
  name        = "rocktalk-reader"
  description = "Read-only access to RockTalk's data in s3://${var.data_bucket} for people outside the project"
  policy      = data.aws_iam_policy_document.reader.json
}

resource "aws_iam_user" "reader" {
  for_each = toset(var.reader_users)
  name     = "rocktalk-reader-${each.value}"
}

resource "aws_iam_user_policy_attachment" "reader" {
  for_each   = aws_iam_user.reader
  user       = each.value.name
  policy_arn = aws_iam_policy.reader[0].arn
}
