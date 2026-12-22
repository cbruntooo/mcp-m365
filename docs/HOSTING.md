# Hosting MCP M365

This version runs locally over MCP stdio. Its Exchange adapter starts a PowerShell process, and its review records live in a local SQLite database. The repository contains working local software; it does not yet provide a hosted MCP endpoint.

## GitHub Pages

GitHub Pages serves a static website from HTML, CSS and JavaScript. It is suitable for project documentation, installation instructions and a clearly labelled browser simulation of the demo.

The current Python server and Exchange Online PowerShell process need a backend runtime. A GitHub Pages deployment cannot run them. A website can call a separately hosted backend, but that backend is still required for real mailbox administration.

Source: [What is GitHub Pages?](https://docs.github.com/en/pages/getting-started-with-github-pages/what-is-github-pages)

## Cloudflare Pages and Workers

Cloudflare Pages Functions can execute server-side request handlers. Cloudflare recommends Workers with Static Assets for new full-stack applications and APIs. A Workers-based MCP interface is an option, but using it with this project's existing PowerShell adapter would require an additional backend capable of running PowerShell.

For this implementation, keeping Python and PowerShell together is the smaller architectural change.

Source: [Cloudflare Pages Functions](https://developers.cloudflare.com/pages/functions/)

## A hosted version of this project

An Azure Container App is a possible host for a container containing Python, PowerShell and the ExchangeOnlineManagement module. Container Apps supports API endpoints, HTTPS ingress and secret configuration. This is a proposed deployment architecture, not a deployment completed by this repository.

Source: [Azure Container Apps overview](https://learn.microsoft.com/en-us/azure/container-apps/overview)

The hosted version would need these changes:

1. Expose the MCP tools over Streamable HTTP and configure the public MCP URL.
2. Authenticate callers and authorise the specific administrators allowed to request and approve grants.
3. Replace terminal-only approval with a hosted approval mechanism bound to the signed-in reviewer and exact plan.
4. Store plans and audit events durably, with suitable transaction handling if multiple instances run.
5. Provision the Exchange application identity and its recipient scope, and inject its credentials through the hosting service.
6. Validate the full read, plan, approve and apply sequence against a designated test mailbox.

The first hosted release can retain certificate-based Exchange authentication from the existing adapter. Choosing a different authentication mechanism requires implementing and testing that mechanism in the target runtime.

Hosting the repository on GitHub does not carry out these deployment steps. The existing automated tests exercise the synthetic backend and mocked Exchange process boundary; they do not establish that a public endpoint or live tenant connection exists.
