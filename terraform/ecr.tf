# deploy-api.yml pushes <name>:<short sha> and <name>:latest here; the box
# pulls the sha tag with its instance role (ECR credential helper, no login).

resource "aws_ecr_repository" "api" {
  name                 = var.name
  image_tag_mutability = "MUTABLE" # :latest moves; re-running a deploy re-pushes its sha tag

  image_scanning_configuration {
    scan_on_push = true
  }
}

resource "aws_ecr_lifecycle_policy" "api" {
  repository = aws_ecr_repository.api.name
  policy = jsonencode({
    rules = [
      {
        rulePriority = 1
        description  = "Untagged images (replaced :latest) after a day"
        selection = {
          tagStatus   = "untagged"
          countType   = "sinceImagePushed"
          countUnit   = "days"
          countNumber = 1
        }
        action = { type = "expire" }
      },
      {
        rulePriority = 2
        description  = "Keep the 20 newest images to roll back to"
        selection = {
          tagStatus   = "any"
          countType   = "imageCountMoreThan"
          countNumber = 20
        }
        action = { type = "expire" }
      },
    ]
  })
}
