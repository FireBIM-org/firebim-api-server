# Keycloak for the firebim realm: the stock image with the FireBIM login, account and welcome themes and the build
# options applied ahead of time, so the server starts with `start --optimized`. Build context: the repository root.
# Metrics include keycloak_user_events_total (user events such as failed sign-ins, labelled by realm, event and error
# only).
ARG KEYCLOAK_VERSION=26.8.3

FROM quay.io/keycloak/keycloak:${KEYCLOAK_VERSION} AS builder

# SAML identity providers are switched off until a restriction to the company's domains exists for them, as there is
# for OpenID Connect ones (keycloak/README.md, "Company identity providers"). The option is a build option, and in
# keycloak.conf it also holds for a start that rebuilds (start without --optimized, start-dev). It has no environment
# variable form: KC_SPI_IDENTITY_PROVIDER__SAML__ENABLED names another option and is ignored.
# The FireBIM welcome page at /, instead of the stock one that redirects to the admin console (keycloak/README.md,
# "Themes").
RUN echo 'spi-identity_provider--saml--enabled=false' >> /opt/keycloak/conf/keycloak.conf \
    && echo 'spi-theme--welcome-theme=firebim' >> /opt/keycloak/conf/keycloak.conf \
    && /opt/keycloak/bin/kc.sh build --db=postgres --health-enabled=true --metrics-enabled=true \
        --event-metrics-user-enabled=true

FROM quay.io/keycloak/keycloak:${KEYCLOAK_VERSION}
COPY --from=builder /opt/keycloak/ /opt/keycloak/
COPY keycloak/themes/firebim/ /opt/keycloak/themes/firebim/

# Clusters run the default; docker-compose runs start-dev instead.
CMD ["start", "--optimized"]
