from django.db import models
from django.core.validators import MaxValueValidator, MinValueValidator
from django.utils.translation import gettext_lazy as _
from core.models import PublicUUIDModel
from users.models import CustomUser

class Order(PublicUUIDModel):
    ORIGIN_BUJITO = 'bujito'
    ORIGIN_SHOP = 'shop'
    ORIGIN_CHOICES = [
        (ORIGIN_BUJITO, _('Commande Bujito')),
        (ORIGIN_SHOP, _('Commande boutique')),
    ]

    STATUS_CHOICES = [
        ('pending', _('En attente')),
        ('processing', _('En traitement')),
        ('shipped', _('Expédiée')),
        ('delivered', _('Livrée')),
        ('cancelled', _('Annulée')),
    ]

    user = models.ForeignKey(CustomUser, on_delete=models.CASCADE, related_name='orders', verbose_name=_("Utilisateur"))
    origin = models.CharField(
        max_length=16,
        choices=ORIGIN_CHOICES,
        default=ORIGIN_BUJITO,
        db_index=True,
        verbose_name=_("Origine"),
    )
    order_date = models.DateTimeField(auto_now_add=True, verbose_name=_("Date de commande"))
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='pending', verbose_name=_("Statut"))
    total_amount = models.DecimalField(max_digits=10, decimal_places=2, default=0.00, verbose_name=_("Montant total"))
    withdrawal_fee = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=0.00,
        verbose_name=_("Frais de retrait"),
    )
    commission_fee = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=0.00,
        verbose_name=_("Frais de commission"),
    )
    quote_ready = models.BooleanField(default=False, verbose_name=_("Devis établi"))
    # Admin : commande passée chez le fournisseur après paiement (filtre « Validé »).
    supplier_ordered_at = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name=_("Commande validée chez le fournisseur le"),
    )
    expected_parcel_count = models.PositiveSmallIntegerField(
        default=1,
        validators=[MinValueValidator(1), MaxValueValidator(100)],
        verbose_name=_("Nombre de colis prévus"),
    )

    # Détails de la demande produit (côté client)
    client_name = models.CharField(max_length=255, blank=True, null=True, verbose_name=_("Nom client"))
    client_phone = models.CharField(max_length=50, blank=True, null=True, verbose_name=_("Téléphone"))
    country = models.CharField(max_length=100, blank=True, null=True, verbose_name=_("Pays"))
    city = models.CharField(max_length=100, blank=True, null=True, verbose_name=_("Ville"))
    product_links = models.TextField(blank=True, null=True, verbose_name=_("Liens produits"))
    quantity = models.PositiveIntegerField(default=1, verbose_name=_("Quantité"))
    comment = models.TextField(blank=True, null=True, verbose_name=_("Commentaire"))

    class Meta:
        ordering = ['-order_date']
        verbose_name = _("Commande")
        verbose_name_plural = _("Commandes")

    def __str__(self):
        return f"Order {self.id} - {self.user.email}"


class OrderImage(PublicUUIDModel):
    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name='images', verbose_name=_("Commande"))
    image = models.ImageField(upload_to='orders/', verbose_name=_("Image"))
    package_index = models.PositiveSmallIntegerField(
        default=0,
        verbose_name=_("Index du colis dans la commande"),
    )
    uploaded_at = models.DateTimeField(auto_now_add=True, verbose_name=_("Date d'upload"))

    class Meta:
        verbose_name = _("Image de commande")
        verbose_name_plural = _("Images de commande")

    def __str__(self):
        return f"OrderImage {self.id} - Order {self.order_id}"


class Parcel(PublicUUIDModel):
    PARCEL_STATUS_CHOICES = [
        ('awaiting_arrival', _("En attente d'arrivée")),
        ('pending', _("Arrivé à l'entrepôt")),
        ('consolidated', _('Groupé')),
        ('in_transit', _('En transit')),
        ('out_for_delivery', _('En cours de livraison')),
        ('delivered', _('Livré')),
        ('exception', _('Exception')),
    ]

    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name='parcels', null=True, blank=True, verbose_name=_("Commande"))
    order_sequence = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        verbose_name=_("Numéro de colis dans la commande"),
    )
    tracking_number = models.CharField(max_length=100, unique=True, null=True, blank=True, verbose_name=_("Numéro de suivi"))
    supplier_tracking_number = models.CharField(
        max_length=100,
        blank=True,
        null=True,
        db_index=True,
        verbose_name=_("Numéro de suivi fournisseur"),
    )
    status = models.CharField(max_length=20, choices=PARCEL_STATUS_CHOICES, default='pending', verbose_name=_("Statut"))
    current_location = models.CharField(max_length=255, blank=True, null=True, verbose_name=_("Emplacement actuel"))

    # Champs additionnels pour l'import Excel
    client_name = models.CharField(max_length=255, blank=True, null=True, verbose_name=_("Nom du client"))
    client_phone = models.CharField(max_length=50, blank=True, null=True, verbose_name=_("Téléphone client"))
    weight_volume = models.CharField(max_length=100, blank=True, null=True, verbose_name=_("Poids/Volume"))
    weight_kg = models.DecimalField(
        max_digits=10,
        decimal_places=3,
        null=True,
        blank=True,
        verbose_name=_("Poids (kg)"),
    )
    volume_cbm = models.DecimalField(
        max_digits=12,
        decimal_places=4,
        null=True,
        blank=True,
        verbose_name=_("Volume (CBM)"),
    )
    warehouse_number = models.CharField(
        max_length=100,
        blank=True,
        null=True,
        verbose_name=_("Emplacement entrepôt"),
        help_text=_("Emplacement physique dans l'entrepôt (ex. étagère 1)."),
    )
    china_arrival_date = models.DateField(
        null=True,
        blank=True,
        verbose_name=_("Date d'arrivée Chine"),
    )

    description = models.TextField(blank=True, null=True, verbose_name=_("Description"))
    image = models.ImageField(upload_to='parcels/', blank=True, null=True, verbose_name=_("Image"))
    last_updated = models.DateTimeField(auto_now=True, verbose_name=_("Dernière mise à jour"))

    class Meta:
        ordering = ['-last_updated']
        verbose_name = _("Colis")
        verbose_name_plural = _("Colis")
        constraints = [
            models.UniqueConstraint(
                fields=['order', 'order_sequence'],
                name='unique_parcel_sequence_per_order',
            ),
        ]

    def __str__(self):
        return self.tracking_number or f"Parcel {self.pk}"


class ParcelImage(PublicUUIDModel):
    """Photos supplémentaires d'un colis (la photo principale reste Parcel.image)."""

    parcel = models.ForeignKey(
        Parcel,
        on_delete=models.CASCADE,
        related_name='extra_images',
        verbose_name=_("Colis"),
    )
    image = models.ImageField(upload_to='parcels/', verbose_name=_("Image"))
    sort_order = models.PositiveSmallIntegerField(default=1, verbose_name=_("Ordre"))
    uploaded_at = models.DateTimeField(auto_now_add=True, verbose_name=_("Date d'upload"))

    class Meta:
        ordering = ['sort_order', 'id']
        verbose_name = _("Image de colis")
        verbose_name_plural = _("Images de colis")

    def __str__(self):
        return f"ParcelImage {self.id} - Parcel {self.parcel_id}"


class Consolidation(PublicUUIDModel):
    CONSOLIDATION_STATUS_CHOICES = [
        ('pending', _('En attente')),
        ('processing', _('En traitement')),
        ('completed', _('Terminé')),
        ('cancelled', _('Annulé')),
    ]

    user = models.ForeignKey(CustomUser, on_delete=models.CASCADE, related_name='consolidations', verbose_name=_("Utilisateur"))
    parcels = models.ManyToManyField(Parcel, related_name='consolidations', verbose_name=_("Colis"))
    request_date = models.DateTimeField(auto_now_add=True, verbose_name=_("Date de demande"))
    status = models.CharField(max_length=20, choices=CONSOLIDATION_STATUS_CHOICES, default='pending', verbose_name=_("Statut"))
    admin_note = models.TextField(
        blank=True,
        default='',
        verbose_name=_("Note admin (groupage)"),
    )
    client_note = models.TextField(
        blank=True,
        default='',
        verbose_name=_("Description client (demande)"),
    )
    weight_kg = models.DecimalField(
        max_digits=10,
        decimal_places=3,
        null=True,
        blank=True,
        verbose_name=_("Poids réel (kg)"),
    )
    billable_weight_kg = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
        verbose_name=_("Poids facturable (kg)"),
    )
    grouping_fee = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
        verbose_name=_("Frais de groupage (USD)"),
    )
    admin_note_image = models.ImageField(
        upload_to='consolidations/',
        blank=True,
        null=True,
        verbose_name=_("Photo note admin (groupage)"),
    )

    class Meta:
        ordering = ['-request_date']
        verbose_name = _("Groupage")
        verbose_name_plural = _("Groupages")

    def __str__(self):
        return f"Consolidation {self.id} - {self.user.email}"


class ConsolidationNoteImage(PublicUUIDModel):
    """Photos jointes à la note admin lors de l'acceptation / refus d'un groupage."""

    consolidation = models.ForeignKey(
        Consolidation,
        on_delete=models.CASCADE,
        related_name='note_images',
        verbose_name=_("Groupage"),
    )
    image = models.ImageField(
        upload_to='consolidations/',
        verbose_name=_("Image"),
    )
    uploaded_at = models.DateTimeField(auto_now_add=True, verbose_name=_("Date d'upload"))

    class Meta:
        ordering = ['uploaded_at', 'id']
        verbose_name = _("Photo note groupage")
        verbose_name_plural = _("Photos note groupage")

    def __str__(self):
        return f"ConsolidationNoteImage {self.id} - Groupage {self.consolidation_id}"


class ConsolidationParcelDecision(PublicUUIDModel):
    """Décision admin par colis au sein d'une demande de groupage."""

    DECISION_CHOICES = [
        ('pending', _('En attente')),
        ('accepted', _('Validé')),
        ('rejected', _('Refusé')),
    ]

    consolidation = models.ForeignKey(
        Consolidation,
        on_delete=models.CASCADE,
        related_name='parcel_decisions',
        verbose_name=_("Groupage"),
    )
    parcel = models.ForeignKey(
        Parcel,
        on_delete=models.CASCADE,
        related_name='consolidation_decisions',
        verbose_name=_("Colis"),
    )
    decision = models.CharField(
        max_length=20,
        choices=DECISION_CHOICES,
        default='pending',
        verbose_name=_("Décision"),
    )
    updated_at = models.DateTimeField(auto_now=True, verbose_name=_("Mis à jour"))

    class Meta:
        unique_together = ('consolidation', 'parcel')
        verbose_name = _("Décision colis (groupage)")
        verbose_name_plural = _("Décisions colis (groupage)")

    def __str__(self):
        return f"Groupage #{self.consolidation_id} / colis #{self.parcel_id}: {self.decision}"


class ImportBatch(PublicUUIDModel):
    """Historique d'un fichier importé (xlsx / csv / zip)."""

    user = models.ForeignKey(
        CustomUser,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='import_batches',
        verbose_name=_("Importé par"),
    )
    file_name = models.CharField(max_length=255, verbose_name=_("Nom du fichier"))
    file_type = models.CharField(max_length=20, blank=True, default='', verbose_name=_("Type"))
    file = models.FileField(
        upload_to='imports/%Y/%m/%d/',
        blank=True,
        null=True,
        verbose_name=_("Fichier"),
    )
    created_count = models.PositiveIntegerField(default=0, verbose_name=_("Créés"))
    updated_count = models.PositiveIntegerField(default=0, verbose_name=_("Mis à jour"))
    failed_count = models.PositiveIntegerField(default=0, verbose_name=_("Échecs"))
    matched_count = models.PositiveIntegerField(default=0, verbose_name=_("Associés"))
    message = models.TextField(blank=True, default='', verbose_name=_("Message"))
    created_at = models.DateTimeField(auto_now_add=True, verbose_name=_("Date d'import"))

    class Meta:
        ordering = ['-created_at']
        verbose_name = _("Import")
        verbose_name_plural = _("Imports")

    def __str__(self):
        return f"{self.file_name} ({self.created_at:%Y-%m-%d %H:%M})"


class ShipmentBatch(PublicUUIDModel):
    """Lot d'expédition MCO (agrégation de colis groupés, 22–46 kg)."""

    STATUS_CHOICES = [
        ('open', _('Ouvert')),
        ('ready', _('Prêt')),
        ('shipped', _('Expédié')),
        ('in_transit', _('En transit')),
        ('arrived', _('Arrivé')),
        ('out_for_delivery', _('En livraison')),
        ('delivered', _('Livré')),
        ('closed', _('Fermé')),
        ('exception', _('Incident')),
    ]

    code = models.CharField(max_length=50, unique=True, verbose_name=_("Code MCO"))
    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default='open',
        verbose_name=_("Statut"),
    )
    total_weight_kg = models.DecimalField(
        max_digits=10,
        decimal_places=3,
        default=0,
        verbose_name=_("Poids total (kg)"),
    )
    total_volume_cbm = models.DecimalField(
        max_digits=12,
        decimal_places=4,
        default=0,
        verbose_name=_("Volume total (CBM)"),
    )
    parcels = models.ManyToManyField(
        Parcel,
        related_name='shipment_batches',
        blank=True,
        verbose_name=_("Colis"),
    )
    created_at = models.DateTimeField(auto_now_add=True, verbose_name=_("Créé le"))
    shipped_at = models.DateTimeField(null=True, blank=True, verbose_name=_("Expédié le"))
    notes = models.TextField(blank=True, default='', verbose_name=_("Notes"))
    admin_description = models.TextField(
        blank=True,
        default='',
        verbose_name=_("Description admin (expédition)"),
    )
    admin_photo = models.ImageField(
        upload_to='shipments/%Y/%m/',
        blank=True,
        null=True,
        verbose_name=_("Photo admin (expédition)"),
    )

    class Meta:
        ordering = ['-created_at']
        verbose_name = _("Lot MCO")
        verbose_name_plural = _("Lots MCO")

    def __str__(self):
        return self.code


class ExpeditionRequest(PublicUUIDModel):
    """Demande d'expédition (Bujito Digital ou autre transitaire)."""

    MODE_CHOICES = [
        ('bujito_digital', _('Expédier par Bujito Digital')),
        ('other_forwarder', _('Expédier par un autre transitaire')),
    ]
    TRANSPORT_CHOICES = [
        ('air', _('Par avion')),
        ('sea', _('Par bateau')),
    ]
    CATEGORY_CHOICES = [
        ('ordinary', _('Colis ordinaire')),
        ('express', _('Express (colis ordinaire)')),
        ('sensitive', _('Colis sensibles')),
        ('phone', _('Téléphone')),
        ('computer', _('Ordinateur')),
    ]
    STATUS_CHOICES = [
        ('quoted', _('En attente frais transfert')),
        ('awaiting_payment', _('En attente de paiement')),
        ('paid', _('Payé')),
        ('shipped', _('Envoyé vers transitaire')),
        ('cancelled', _('Annulé')),
    ]

    user = models.ForeignKey(
        CustomUser,
        on_delete=models.CASCADE,
        related_name='expeditions',
        verbose_name=_("Client"),
    )
    parcels = models.ManyToManyField(
        Parcel,
        related_name='expeditions',
        verbose_name=_("Colis"),
    )
    mode = models.CharField(max_length=30, choices=MODE_CHOICES, verbose_name=_("Mode"))
    transport_mode = models.CharField(
        max_length=10,
        choices=TRANSPORT_CHOICES,
        blank=True,
        null=True,
        verbose_name=_("Transport (avion / bateau)"),
    )
    shipping_category = models.CharField(
        max_length=20,
        choices=CATEGORY_CHOICES,
        blank=True,
        null=True,
        verbose_name=_("Catégorie d'expédition (avion)"),
    )
    forwarder_address = models.TextField(
        blank=True,
        default='',
        verbose_name=_("Adresse autre transitaire"),
    )
    outbound_tracking_number = models.CharField(
        max_length=100,
        blank=True,
        default='',
        verbose_name=_("N° suivi envoi vers transitaire"),
    )
    weight_kg = models.DecimalField(
        max_digits=10,
        decimal_places=3,
        default=0,
        verbose_name=_("Poids (kg)"),
    )
    volume_cbm = models.DecimalField(
        max_digits=12,
        decimal_places=4,
        default=0,
        verbose_name=_("Volume (CBM)"),
    )
    grouping_fee = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=0,
        verbose_name=_("Frais de groupage (USD)"),
    )
    shipping_fee = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=0,
        verbose_name=_("Frais d'expédition (USD)"),
    )
    forwarder_delivery_fee = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=0,
        verbose_name=_("Frais transfert autre transitaire (USD)"),
    )
    cbm_fee = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=0,
        verbose_name=_("Frais CBM total (USD)"),
    )
    cbm_fee_advance = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=0,
        verbose_name=_("Acompte CBM 50% (USD)"),
    )
    loyalty_discount_usd = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=0,
        verbose_name=_("Réduction / reste aérien 5★ (USD)"),
        help_text=_("Reste à payer plus tard : 50 % à l'avance pour clients 5★ (avion)."),
    )
    total_due_now = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=0,
        verbose_name=_("Montant dû maintenant (USD)"),
    )
    was_grouped = models.BooleanField(default=False, verbose_name=_("Colis groupé"))
    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default='awaiting_payment',
        verbose_name=_("Statut"),
    )
    created_by = models.ForeignKey(
        CustomUser,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='expeditions_created',
        verbose_name=_("Créé par"),
    )
    created_at = models.DateTimeField(auto_now_add=True, verbose_name=_("Créé le"))
    paid_at = models.DateTimeField(null=True, blank=True, verbose_name=_("Payé le"))
    shipped_at = models.DateTimeField(null=True, blank=True, verbose_name=_("Envoyé le"))

    class Meta:
        ordering = ['-created_at']
        verbose_name = _("Demande d'expédition")
        verbose_name_plural = _("Demandes d'expédition")

    def __str__(self):
        return f"Expedition #{self.pk} — {self.mode} ({self.status})"
