"""OrgFS protected section roots: the declarable protected-directory roots.

Decision (OrgFS admission section roots, 2026-12-07, PR of branch
feat/orgfs-admission-snapshots; approved by t1rd, precedent
``mobe.kernel.EXPOSURE_KINDS``): the grants directory path and the map of
directories a space owner may declare as protected section roots are defined
once, here. The org directory models re-export these same objects; the
directory store (``SERVICE_GRANTS_DIR``) and the OrgFS admission policy take
them from the kernel face, so neither reaches into the org directory for
them. This module imports nothing from domain or edge. Loading the kernel
face therefore loads this module, also on the upgrade tail, so it is listed
in the post-install surface.
"""

from types import MappingProxyType

__all__ = ["SERVICE_GRANTS_ROOT", "DECLARABLE_SECTION_ROOTS"]

SERVICE_GRANTS_ROOT = "directory/service-grants"
DECLARABLE_SECTION_ROOTS = MappingProxyType({SERVICE_GRANTS_ROOT: "service-grants"})
