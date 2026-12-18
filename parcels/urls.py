from django.urls import path
from .views import (
    OrderListCreateView,
    OrderDetailView,
    ParcelListCreateView,
    ParcelDetailView,
    ParcelTrackView,
    ParcelGroupView,
    ConsolidationListView,
    ConsolidationDetailView,
    ParcelBulkImportView,
    ParcelImagesZipImportView,
    ImportBatchListView,
    ParcelBulkStatusView,
    ShipmentBatchListCreateView,
    ShipmentBatchGenerateView,
    ShipmentBatchDetailView,
    ShipmentBatchBulkStatusView,
    ConsolidationBulkStatusView,
    ExpeditionQuoteView,
    ExpeditionListCreateView,
    ExpeditionDetailView,
    ExpeditionPaidAtOfficeView,
    OrderSupplierValidateView,
)

urlpatterns = [
    # URLs pour les commandes (maintenant directement sous /api/orders/ après inclusion)
    # pk = UUID public (ou PK entière en secours) via UUIDLookupMixin / resolve_uuid_or_pk
    path('orders/', OrderListCreateView.as_view(), name='order-list-create'),
    path('orders/<str:pk>/', OrderDetailView.as_view(), name='order-detail'),
    path(
        'orders/<str:pk>/supplier-validate/',
        OrderSupplierValidateView.as_view(),
        name='order-supplier-validate',
    ),

    # URL pour l'import bulk
    path('parcels/bulk/', ParcelBulkImportView.as_view(), name='parcel-bulk-import'),
    path('parcels/bulk-status/', ParcelBulkStatusView.as_view(), name='parcel-bulk-status'),
    path('parcels/import-images/', ParcelImagesZipImportView.as_view(), name='parcel-images-zip-import'),
    path('parcels/imports/', ImportBatchListView.as_view(), name='parcel-imports-list'),

    # URL pour le groupage de colis
    path('parcels/group/', ParcelGroupView.as_view(), name='parcel-group'),
    path('parcels/groups/', ConsolidationListView.as_view(), name='consolidation-list'),
    path('parcels/groups/bulk-status/', ConsolidationBulkStatusView.as_view(), name='consolidation-bulk-status'),
    path('parcels/groups/<str:pk>/', ConsolidationDetailView.as_view(), name='consolidation-detail'),

    # Expéditions (devis + paiement client)
    path('expeditions/quote/', ExpeditionQuoteView.as_view(), name='expedition-quote'),
    path('expeditions/', ExpeditionListCreateView.as_view(), name='expedition-list-create'),
    path('expeditions/<str:pk>/', ExpeditionDetailView.as_view(), name='expedition-detail'),
    path(
        'expeditions/<str:pk>/paid-at-office/',
        ExpeditionPaidAtOfficeView.as_view(),
        name='expedition-paid-at-office',
    ),

    # Lots MCO
    path('shipments/', ShipmentBatchListCreateView.as_view(), name='shipment-list-create'),
    path('shipments/generate/', ShipmentBatchGenerateView.as_view(), name='shipment-generate'),
    path('shipments/bulk-status/', ShipmentBatchBulkStatusView.as_view(), name='shipment-bulk-status'),
    path('shipments/<str:pk>/', ShipmentBatchDetailView.as_view(), name='shipment-detail'),

    # URLs pour les colis (maintenant directement sous /api/parcels/ après inclusion)
    path('parcels/', ParcelListCreateView.as_view(), name='parcel-list-create'),
    path('parcels/<str:tracking_number>/', ParcelDetailView.as_view(), name='parcel-detail'),
    path('parcels/<str:tracking_number>/track/', ParcelTrackView.as_view(), name='parcel-track'),
]
