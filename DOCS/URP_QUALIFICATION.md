# URP qualification

Initial implementation checkpoint. Not a completed or qualified pipeline.
Native-only path reuses the existing CPU inference adapter, with no legacy
repair/anatomy/refinement. Windows end-to-end inference, real photographs,
GPU execution, registration, independent anatomy, fusion, unified geometry,
topology and comparative evaluation are unqualified. Private photographs
and model caches are not available in the connector environment.

Controlled tests in tests/test_urp.py cover isolated storage, native cache,
full OBJ export, cancellation after publication, explicit GPU rejection,
and actual Qt CTA/inspector availability with an injected tetrahedron provider.
Tests are authored but not yet verified by execution. No CI run was returned
for the initial push; existing workflow branch filters exclude development/urp.
