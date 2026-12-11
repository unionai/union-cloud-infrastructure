export BUCKET_NAME = "union-public"

.PHONY: requirements
requirements:
	pip install -r requirements.txt

.PHONY: cf-lint
cf-lint: requirements
	cfn-lint ./union-ai-admin/aws/*.yaml

.PHONY: create-stack
create-stack: requirements cf-lint
	aws cloudformation create-stack \
	  --output text \
	  --stack-name union-ai-admin \
	  --template-body file://./union-ai-admin/aws/union-ai-admin.template.yaml \
	  --capabilities CAPABILITY_IAM CAPABILITY_NAMED_IAM CAPABILITY_AUTO_EXPAND

# RELEASE_TAG=v5.1.1 make release_cloudformation
.PHONY: release_cloudformation
release_cloudformation:
	# Create Git Release
	git tag $(RELEASE_TAG)
	git push origin $(RELEASE_TAG)

	# Create directory for the new release
	aws s3api put-object --bucket $(BUCKET_NAME) --key templates/$(RELEASE_TAG)/
	# Upload the CloudFormation template to the new release directory
	aws s3 cp ./union-ai-admin/aws/union-ai-admin-role.template.yaml s3://$(BUCKET_NAME)/templates/$(RELEASE_TAG)/union-ai-admin-role.template.yaml

# DEPLOYMENT_ACCESS_VERSION=v1 make release_deployment_access
.PHONY: release_deployment_access
release_deployment_access:
	$(if $(DEPLOYMENT_ACCESS_VERSION),,$(error set DEPLOYMENT_ACCESS_VERSION, for example v1))
	@# A published version is immutable: customers relaunch stacks from the same link.
	@if aws s3api list-objects-v2 --bucket $(BUCKET_NAME) --prefix templates/deployment-access/$(DEPLOYMENT_ACCESS_VERSION)/ --max-items 1 --query 'Contents[0].Key' --output text | grep -qv '^None$$'; then \
	  echo "templates/deployment-access/$(DEPLOYMENT_ACCESS_VERSION)/ is already published; bump DEPLOYMENT_ACCESS_VERSION" >&2; exit 1; fi
	aws s3 cp ./union-ai-admin/aws/union-roles-anywhere.template.yaml s3://$(BUCKET_NAME)/templates/deployment-access/$(DEPLOYMENT_ACCESS_VERSION)/union-roles-anywhere.template.yaml
	aws s3 cp ./union-ai-admin/aws/union-access-keys.template.yaml s3://$(BUCKET_NAME)/templates/deployment-access/$(DEPLOYMENT_ACCESS_VERSION)/union-access-keys.template.yaml
