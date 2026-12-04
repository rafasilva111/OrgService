"""Edit a request: title, description, the offering's questions and files."""

from django import forms
from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import PermissionDenied, ValidationError
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.translation import gettext_lazy as _
from django.utils.translation import pgettext_lazy
from django.views.generic import View

from apps.people.models import Person
from apps.requests.editing import (
    can_change_offering,
    can_edit,
    change_offering,
    offering_tree,
    org_places,
    update_request,
)
from apps.requests.pending_uploads import PendingUploads


class RequestFieldsForm(forms.Form):
    title = forms.CharField(label=_("Title"), max_length=255)
    description = forms.CharField(
        label=_("Description"), required=False, widget=forms.Textarea(attrs={"rows": 3})
    )


class RequestEditView(LoginRequiredMixin, View):
    """Change a request's fields. Files are replaced by uploading another (the
    previous one stays as an older version). Only for the people of its offering
    (``apps.requests.editing.can_edit``).

    The top of the page moves the request to another service, offering or
    version (``RequestChangeOfferingView``) for holders of
    ``request.change_offering``, who may open the page for that alone.
    """

    template_name = "requests/edit.html"

    def setup_request(self, request, pk):
        from apps.requests.views import visible_requests

        self.req = get_object_or_404(
            visible_requests(request.user).select_related(
                "offering__service", "service__organization"
            ),
            pk=pk,
        )
        self.can_edit_fields = can_edit(request.user, self.req)
        self.can_change_offering = can_change_offering(request.user, self.req)
        if not (self.can_edit_fields or self.can_change_offering):
            raise PermissionDenied(_("You cannot change this request."))

    def answers_form(self, data=None, files=None):
        from apps.offerings.request_form import RequestAnswersForm, initial_from_answers

        specs = (
            list(self.req.offering.form_fields.order_by("order")) if self.req.offering_id else []
        )
        return RequestAnswersForm(
            specs,
            data=data,
            files=files,
            initial=initial_from_answers(specs, self.req.form_data),
            existing_files={a.field_key: a for a in self.req.attachments.all()},
            pending=PendingUploads(self.request.session),
            offering_id=self.req.offering_id,
        )

    def places(self):
        """The district, municipality and parish of the organization that owns
        the request's service, as :func:`apps.requests.editing.org_places`."""
        org = self.req.service.organization if self.req.service_id else None
        return org_places(org)

    def render_page(self, fields_form, answers_form, status=200):
        places = self.places()
        return render(
            self.request,
            self.template_name,
            {
                "req": self.req,
                "fields_form": fields_form,
                "answers_form": answers_form,
                "can_edit_fields": self.can_edit_fields,
                # Distrito / Concelho / Freguesia of the service's organization.
                "places": [
                    (pgettext_lazy("place", "District"), places["district"]["name"]),
                    (pgettext_lazy("place", "Municipality"), places["municipality"]["name"]),
                    (pgettext_lazy("place", "Parish"), places["parish"]["name"]),
                ],
                # The service / offering / version selector at the top of the page.
                "can_change_offering": self.can_change_offering,
                "offering_tree": offering_tree(self.request.user)
                if self.can_change_offering
                else None,
                "offering_current": {
                    "district": places["district"]["id"],
                    "municipality": places["municipality"]["id"],
                    "parish": places["parish"]["id"],
                    "service": self.req.service_id,
                    "offering": self.req.offering.name if self.req.offering_id else "",
                    "version": self.req.offering_id,
                },
                "breadcrumbs": [
                    (_("Requests"), reverse("requests:index")),
                    (
                        f"#{self.req.pk} {self.req.title}",
                        reverse("requests:detail", args=[self.req.pk]),
                    ),
                    (_("Edit"), None),
                ],
            },
            status=status,
        )

    def get(self, request, pk):
        self.setup_request(request, pk)
        fields = RequestFieldsForm(
            initial={"title": self.req.title, "description": self.req.description}
        )
        return self.render_page(fields, self.answers_form())

    def post(self, request, pk):
        self.setup_request(request, pk)
        if not self.can_edit_fields:
            raise PermissionDenied(_("You cannot change this request."))
        fields = RequestFieldsForm(request.POST)
        answers = self.answers_form(request.POST, request.FILES)
        if fields.is_valid() and answers.is_valid():
            try:
                update_request(
                    self.req,
                    title=fields.cleaned_data["title"],
                    description=fields.cleaned_data["description"],
                    answers_form=answers,
                    person=Person.objects.filter(user=request.user).first(),
                )
            except ValidationError as exc:
                fields.add_error(None, exc)
            else:
                messages.success(request, _("Request updated."))
                return redirect("requests:detail", pk=self.req.pk)
        answers.keep_uploads()  # a browser never re-fills a file input
        return self.render_page(fields, answers, status=400)


class RequestChangeOfferingView(LoginRequiredMixin, View):
    """Move a request to another service, offering or version (POST ``offering``,
    the version's pk): its plan starts over there. Needs ``request.change_offering``
    on the request's service (superusers always may)."""

    def post(self, request, pk):
        from apps.offerings.models import ServiceOffering
        from apps.requests.views import visible_requests

        req = get_object_or_404(
            visible_requests(request.user).select_related("offering", "service"), pk=pk
        )
        if not can_change_offering(request.user, req):
            raise PermissionDenied(_("You can't change this request's offering."))
        try:
            offering = ServiceOffering.objects.get(pk=int(request.POST.get("offering", "")))
        except (ValueError, ServiceOffering.DoesNotExist):
            messages.error(request, _("Choose a version."))
            return redirect("requests:edit", pk=req.pk)
        try:
            change_offering(req, offering, user=request.user)
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
        else:
            messages.success(
                request,
                _("The request now runs %(offering)s v%(version)s: its steps started over.")
                % {"offering": offering.name, "version": offering.version},
            )
        return redirect("requests:edit", pk=req.pk)
