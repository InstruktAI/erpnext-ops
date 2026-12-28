# The ERPNext image our sites run: what goes into it, how it is built and how it
# is labelled. A pull request, a verification run and the publisher all build
# from this file, so what they check is what is published.
#
#   docker buildx bake --file image/docker-bake.hcl --load
#
# Renovate reads and updates the marked pins (renovate.json).
# project/erpnext-ops/procedure/upgrade-bench-image says what an update needs.

# The release of this image, as major.minor.patch. It advances with every change
# to image/ or apps/site_blueprint/, and a published tag never changes. A major
# release needs a change in the deployment, which UPGRADING.md describes.
variable "IMAGE_TAG" {
  default = "1.0.0"
}

# Upstream publishes no base image for some Frappe releases. Following the image
# keeps Renovate from proposing a Frappe release that cannot be built yet.
# renovate: datasource=docker depName=frappe/base
variable "FRAPPE_VERSION" {
  default = "v16.68.0"
}

# renovate: datasource=github-tags depName=frappe/erpnext
variable "ERPNEXT_VERSION" {
  default = "v16.64.1"
}

# renovate: datasource=github-tags depName=frappe/hrms
variable "HRMS_VERSION" {
  default = "v16.62.0"
}

# renovate: datasource=docker depName=frappe/build
variable "BUILD_IMAGE" {
  default = "frappe/build:v16.68.0@sha256:ef29872904ffb18bb4963bb705fe7fb9bda4f2a5d95060244c37d427639d840f"
}

# renovate: datasource=docker depName=frappe/base
variable "BASE_IMAGE" {
  default = "frappe/base:v16.68.0@sha256:6a007cc5784562e0cc650bc674106d846bf41a5991e1e43a7fbd3e54a5d924c3"
}

# The start scripts and nginx template of the containers.
# renovate: datasource=git-refs depName=https://github.com/frappe/frappe_docker branch=main
variable "FRAPPE_DOCKER_REVISION" {
  default = "2555cfab0968e35a770920191ec22b893312d19e"
}

# The two values the builder supplies about its own checkout. An image built
# without them says so and cannot be published.
variable "REVISION" {
  default = "unknown"
}

variable "SITE_BLUEPRINT_VERSION" {
  default = "unknown"
}

target "default" {
  context    = "image"
  dockerfile = "Containerfile"
  platforms  = ["linux/arm64"]
  tags       = ["morriz/erpnext-hrms:${IMAGE_TAG}"]
  contexts = {
    frappe_docker  = "https://github.com/frappe/frappe_docker.git#${FRAPPE_DOCKER_REVISION}"
    site_blueprint = "apps/site_blueprint"
  }
  args = {
    BUILD_IMAGE     = BUILD_IMAGE
    BASE_IMAGE      = BASE_IMAGE
    FRAPPE_VERSION  = FRAPPE_VERSION
    ERPNEXT_VERSION = ERPNEXT_VERSION
    HRMS_VERSION    = HRMS_VERSION
  }
  # The base image carries labels that name frappe_docker as the source; these
  # take their place.
  labels = {
    "org.opencontainers.image.title"       = "ERPNext with HRMS and site_blueprint"
    "org.opencontainers.image.source"      = "https://github.com/InstruktAI/erpnext-ops"
    "org.opencontainers.image.url"         = "https://github.com/InstruktAI/erpnext-ops"
    "org.opencontainers.image.revision"    = REVISION
    "org.opencontainers.image.version"     = IMAGE_TAG
    "org.opencontainers.image.base.name"   = "docker.io/${split("@", BASE_IMAGE)[0]}"
    "org.opencontainers.image.base.digest" = split("@", BASE_IMAGE)[1]
    "ai.instrukt.erpnext-ops.frappe"         = FRAPPE_VERSION
    "ai.instrukt.erpnext-ops.erpnext"        = ERPNEXT_VERSION
    "ai.instrukt.erpnext-ops.hrms"           = HRMS_VERSION
    "ai.instrukt.erpnext-ops.site-blueprint" = SITE_BLUEPRINT_VERSION
    "ai.instrukt.erpnext-ops.frappe-docker"  = FRAPPE_DOCKER_REVISION
  }
}
